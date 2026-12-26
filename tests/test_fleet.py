"""python -m unittest discover tests   (no server needed)"""

import contextlib
import io
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from puretalk import Bot, fleet  # noqa: E402


class FleetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.dir / "cfg"), "PURETALK_STORE": str(ROOT)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("PURETALK_URL", None)

    def config(self, text):
        path = self.dir / "bots.toml"
        path.write_text(textwrap.dedent(text))
        return path

    def fails(self, text, message):
        with self.assertRaisesRegex(fleet.ConfigError, message):
            fleet.load_config(self.config(text))


class Config(FleetTest):
    def test_reads_store_bots_and_your_own(self):
        (self.dir / "mybot.py").write_text("")
        url, bots = fleet.load_config(self.config("""
            url = "https://chat.example/"
            [bots.hangman]
            rooms = ["a", "b"]
            [bots.mine]
            file = "./mybot.py"
            args = ["./x.gb", "--fast"]
            env.KEY = 5
            [bots.off]
            use = "echo"
            enabled = false
        """))
        self.assertEqual(url, "https://chat.example")
        self.assertEqual(list(bots), ["hangman", "mine"])
        self.assertEqual((bots["hangman"]["name"], bots["hangman"]["rooms"]), ("HangmanBot", ["a", "b"]))
        self.assertEqual(bots["mine"]["args"], [str(self.dir.resolve() / "x.gb"), "--fast"])
        self.assertEqual(bots["mine"]["env"], {"KEY": "5"})

    def test_says_what_to_fix(self):
        self.fails("[bots.nope]", "no bot called 'nope'")
        self.fails("[bots.echo]\nroom = 'x'", "unknown setting room")
        self.fails("[bots.echo]\nrooms = 'x'", "must be a list")
        self.fails("[bots.gifs]", "needs env.GIPHY_API_KEY: A free key")
        self.fails("[bots.gifs]\nenv.GIPHY_API_KEY = 'your-key'", "needs env.GIPHY_API_KEY")
        self.fails("[bots.tetris]", "needs args")
        self.fails("[bots.trivia]\nrooms = ['a', 'b']", "one room at a time")
        self.fails("[bots.echo]\n[bots.two]\nuse = 'echo'", "both called 'EchoBot'")
        self.fails("[bots.echo", "bots.toml:")
        self.fails("hangman = 1", "unknown setting hangman")

    def test_notes_bots_that_share_a_command(self):
        both = "[bots.pool]\nrooms = ['a']\n[bots.maze]\nrooms = ['%s']\n"
        self.assertRegex(" ".join(fleet.clashes(fleet.load_config(self.config(both % "a"))[1])), "maze and pool .*!shoot")
        self.assertEqual(fleet.clashes(fleet.load_config(self.config(both % "b"))[1]), [])

    def test_every_store_snippet_is_valid_toml(self):
        for bot_id, m in fleet.load_store().items():
            fleet.tomllib.loads(fleet.snippet(bot_id, m))


class Running(FleetTest):
    BOT = """
        import os, sys, time
        print("up", os.environ["PURETALK_BOT_NAME"], os.environ.get("PURETALK_ROOMS"), os.environ["PURETALK_TOKEN"], "OTHER" in os.environ, flush=True)
        if "crash" in sys.argv:
            sys.exit(3)
        try:
            time.sleep(60)
        except KeyboardInterrupt:
            print("bye", flush=True)
    """

    def test_supervises_restarts_and_reloads(self):
        (self.dir / "b.py").write_text(textwrap.dedent(self.BOT))
        os.environ["PURETALK_TOKEN"] = "outer"
        self.addCleanup(os.environ.pop, "PURETALK_TOKEN", None)
        path = self.config("""
            [bots.one]
            file = "./b.py"
            token = "t1"
            rooms = ["a", "b"]
            env.OTHER = "x"
            [bots.two]
            file = "./b.py"
            token = "t2"
            args = ["crash"]
        """)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(fleet, "POLL_SECONDS", 0.05), mock.patch.object(fleet.signal, "signal"):
            f = fleet.Fleet(path, self.dir / "state")
            t = threading.Thread(target=f.run)
            t.start()
            try:
                self.wait(out, r"one +\| up one a,b t1 True")
                self.wait(out, r"two +\| up two None t2 False")
                self.wait(out, r"two +\| stopped \(exit code 3\); starting again")
                pid = f.runners["one"].proc.pid

                path.write_text("[bots.one\n")  # a mistake: everything keeps running
                self.wait(out, "has a mistake")
                self.assertIsNone(f.runners["one"].proc.poll())

                self.config("""
                    [bots.one]
                    file = "./b.py"
                    token = "t1"
                    rooms = ["a", "b"]
                    env.OTHER = "x"
                    [bots.three]
                    file = "./b.py"
                    token = "t3"
                """)
                self.wait(out, r"three +\| up three")
                self.assertEqual(sorted(f.runners), ["one", "three"])
                self.assertEqual(f.runners["one"].proc.pid, pid)  # unchanged: not restarted
            finally:
                f._stop.set()
                t.join(20)
        self.assertRegex(out.getvalue(), r"one +\| bye")

    def test_one_approval_makes_every_missing_account(self):
        (self.dir / "b.py").write_text(textwrap.dedent(self.BOT))
        path = self.config("[bots.one]\nfile='./b.py'\n[bots.two]\nfile='./b.py'\n[bots.three]\nfile='./b.py'\n")
        calls = []

        def request(url, method, where, body=None, token=None):
            calls.append((method, where))
            if (method, where) == ("GET", "/api/bots"):
                return {"bots": [{"name": "Two", "user_id": "u2"}]}
            if (method, where) == ("POST", "/api/bots") and body["name"] == "three":
                raise fleet.PureTalkError("POST /api/bots: HTTP 400 limit_reached")
            return {"token": f"tok-{(body or {}).get('name', 'two')}"}

        login = mock.Mock(return_value={"session_id": "s"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(fleet, "request", request), mock.patch.object(fleet, "device_login", login), \
                mock.patch.object(fleet, "POLL_SECONDS", 0.05), mock.patch.object(fleet.signal, "signal"):
            f = fleet.Fleet(path, self.dir / "state")
            t = threading.Thread(target=f.run)
            t.start()
            try:
                self.wait(out, r"up one None tok-one")
                self.wait(out, r"up two None tok-two")
                self.wait(out, "already has the most bots")
                time.sleep(0.3)
            finally:
                f._stop.set()
                t.join(20)
        self.assertEqual(login.call_count, 1)
        self.assertIn(("POST", "/api/bots/u2/token"), calls)

    def wait(self, out, pattern, seconds=15):
        import re

        end = time.time() + seconds
        while time.time() < end:
            if re.search(pattern, out.getvalue()):
                return
            time.sleep(0.05)
        self.fail(f"never saw {pattern!r} in:\n{out.getvalue()}")


class RoomlessTest(unittest.TestCase):
    def test_empty_rooms_means_no_room_and_leaving_it_out_the_usual_ones(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bots.toml"
            path.write_text('[bots.hangman]\nrooms = []\n[bots.chess]\n')
            url, bots = fleet.load_config(path)
            env = {i: fleet.Runner(i, s, url, "bot_x", Path(d))._env(Path(d)) for i, s in bots.items()}
        self.assertEqual(env["hangman"]["PURETALK_ROOMS"], "none")
        self.assertNotIn("PURETALK_ROOMS", env["chess"])
        with mock.patch.dict("os.environ", env["hangman"]):
            self.assertEqual(Bot("X", rooms=["global_sfw_lounge"]).homes, [])


if __name__ == "__main__":
    unittest.main()

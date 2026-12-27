"""python -m unittest discover tests   (no server needed)"""

import contextlib
import io
import os
import signal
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


def setUpModule():
    # Started with & by a shell, a program ignores Ctrl+C, and so would the bots started here.
    signal.signal(signal.SIGINT, signal.default_int_handler)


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


class StoreMode(FleetTest):
    """Bots picked in a server's admin panel. The server is someone else's: it can ask for anything."""

    ID = "0123456789abcdef"

    def bot(self, **changes):
        return {"id": self.ID, "use": "hangman", "name": "Hang", "rooms": ["global_sfw_lounge"], "settings": {}, "token": "bot_" + "a" * 32, **changes}

    def sync(self, f, bots, known=None):
        asked = []

        def request(url, method, path, body=None, token=None):
            asked.append((url, path, token, body))
            return {"bots": bots, "known": [b.get("id") for b in bots] if known is None else known}

        f._next = 0
        with mock.patch.dict(os.environ, {"PURETALK_RUNNER_TOKEN": "s" * 40}), mock.patch.object(fleet, "request", request), contextlib.redirect_stdout(io.StringIO()):
            f.reload()
        return asked[0]

    def fleet(self, maximum=3):
        return fleet.StoreFleet("http://server:8787/", self.dir / "state", maximum)

    def test_offers_the_store_with_its_settings(self):
        f = self.fleet()
        url, path, token, body = self.sync(f, [])
        self.assertEqual((url, path, token, body["max"]), ("http://server:8787", "/api/bot-runner/sync", "s" * 40, 3))
        store = {b["id"]: b for b in body["store"]}
        self.assertEqual([(s["key"], s["required"]) for s in store["gifs"]["settings"]], [("GIPHY_API_KEY", True)])
        self.assertEqual([s["key"] for s in store["maze"]["settings"]], ["--size"])
        self.assertTrue(store["trivia"]["one_room"])
        self.assertNotIn("tetris", store)  # needs a file
        self.assertNotIn("file", store["hangman"])

    def test_runs_what_was_picked(self):
        f = self.fleet()
        self.sync(f, [self.bot(use="maze", settings={"--size": "9"}), self.bot(id="f" * 16, use="gifs", settings={"GIPHY_API_KEY": "k"})])
        maze, gifs = f.specs.values()
        self.assertEqual((maze["args"], maze["env"], Path(maze["file"]).name), (["--size", "9"], {}, "maze.py"))
        self.assertEqual(gifs["env"], {"GIPHY_API_KEY": "k"})

    def test_a_hostile_server_gets_nothing_else_run(self):
        f = self.fleet()
        bad = [
            self.bot(use="../../etc"), self.bot(use="tetris"), self.bot(id="../../x"), self.bot(id="x"), self.bot(token="x"), self.bot(token=None),
            self.bot(settings={"PYTHONPATH": "/tmp"}), self.bot(settings={"LD_PRELOAD": "x"}), self.bot(settings=[1]), self.bot(rooms=[]), self.bot(rooms=["a,b"]), self.bot(name="a\0"),
            self.bot(use="maze", settings={"--size": "--evil"}), self.bot(use="maze", settings={"--other": "1"}), {}, None, "x",
        ]
        for b in bad:
            self.sync(f, [b], known=[])
            self.assertEqual(f.specs, {}, b)
        # Extra fields are ignored, not used.
        self.sync(f, [self.bot(file="/tmp/evil.py", requires=["evil"], args=["x"])])
        spec = f.specs[self.ID]
        self.assertEqual((Path(spec["file"]).name, spec["requires"], spec["args"]), ("hangman.py", ["pillow"], []))
        self.sync(f, [self.bot(id=f"{i:016x}") for i in range(9)])
        self.assertEqual(len(f.specs), 3)

    def test_keeps_running_when_the_server_is_away_and_cleans_up_removed_bots(self):
        f = self.fleet()
        self.sync(f, [self.bot()])
        with mock.patch.dict(os.environ, {"PURETALK_RUNNER_TOKEN": "s" * 40}), mock.patch.object(fleet, "request", side_effect=OSError("down")), contextlib.redirect_stdout(io.StringIO()):
            f._next = 0
            f.reload()
        self.assertEqual(list(f.specs), [self.ID])
        for name in (self.ID, "f" * 16, "puretalk"):
            (self.dir / "state" / name).mkdir(parents=True)
        self.sync(f, [], known=[self.ID])  # switched off: its saved games stay
        self.assertTrue((self.dir / "state" / self.ID).exists())
        self.assertFalse((self.dir / "state" / ("f" * 16)).exists())
        self.sync(f, [], known=[])
        self.assertFalse((self.dir / "state" / self.ID).exists())
        self.assertTrue((self.dir / "state/puretalk").exists())


if __name__ == "__main__":
    unittest.main()

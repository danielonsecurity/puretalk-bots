"""Checks every bot in store/ and writes store/index.json, which the bot store on
puretalk.chat reads.

    python store/build.py            write it
    python store/build.py --check    only check (also on every pull request)
"""

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from puretalk.fleet import load_store, tomllib  # noqa: E402

CATEGORIES = {"games", "fun", "ai", "tools"}
REQUIRED = {"name": 40, "icon": 8, "category": 10, "tagline": 90, "description": 400, "author": 39, "file": 100, "bot_name": 32}
OPTIONAL = {"rooms", "adult", "private", "requires", "image", "commands", "settings"}
SECRET = re.compile(r"bot_[0-9a-f]{20,}|gsk_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}")


def problems(bot_id: str, m: dict) -> list:
    out = []
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,29}", bot_id):
        out.append("the file name must be 2 to 30 of a-z, 0-9 and -")
    for key, longest in REQUIRED.items():
        if not isinstance(m.get(key), str) or not m[key].strip():
            out.append(f"{key} is missing")
        elif len(m[key]) > longest:
            out.append(f"{key} is longer than {longest} characters")
    unknown = set(m) - set(REQUIRED) - OPTIONAL
    if unknown:
        out.append(f"unknown: {', '.join(sorted(unknown))}")
    if out:
        return out
    if m["category"] not in CATEGORIES:
        out.append(f"category must be one of {', '.join(sorted(CATEGORIES))}")
    if not re.fullmatch(r"[A-Za-z0-9-]+", m["author"]):
        out.append("author must be a GitHub name")
    if m.get("rooms", "one") != "one":
        out.append('rooms can only be "one"; leave it out otherwise')
    if m.get("private", True) is not True:
        out.append("private can only be true; leave it out otherwise")
    for r in m.get("requires", []):
        if not re.fullmatch(r"[A-Za-z0-9._-]+(\[[a-z,]+\])?([<>=!~]=?[0-9.*]+(,[<>=!~]=?[0-9.*]+)*)?", r):
            out.append(f"requires: {r!r} must be a package from PyPI, like pillow or pillow>=10")
    for key, kinds in (("file", (".py",)), ("image", (".png", ".gif", ".jpg", ".webp"))):
        if key not in m:
            continue
        path = (ROOT / m[key]).resolve()
        if ROOT not in path.parents or path.suffix not in kinds or not path.is_file():
            out.append(f"{key}: no such file {m[key]} ({' '.join(kinds)})")
        elif key == "image" and path.stat().st_size > 1_000_000:
            out.append("image is over 1 MB")
        elif key == "file":
            source = path.read_text(encoding="utf-8")
            try:
                ast.parse(source)
            except SyntaxError as e:
                out.append(f"{m['file']} has a syntax error: {e}")
            if SECRET.search(source):
                out.append(f"{m['file']} contains what looks like a token or API key: revoke it, then remove it")
    for c in m.get("commands", []):
        if not (isinstance(c, list) and len(c) == 2 and all(isinstance(x, str) and len(x) <= 60 for x in c)):
            out.append(f'commands: {c!r} must be ["!command", "what it does"]')
    for s in m.get("settings", []):
        if set(s) - {"line", "help", "required"} or not isinstance(s.get("help"), str):
            out.append(f"settings: {s!r} needs line and help (and maybe required)")
            continue
        try:
            keys = set(tomllib.loads(s.get("line", "")))
        except tomllib.TOMLDecodeError:
            keys = set()
        if not keys or keys - {"env", "args", "name"} or "\n" in s["line"]:
            out.append(f"settings: line must be one bots.toml line setting env.X, args or name, not {s.get('line')!r}")
    return out


def main() -> None:
    store = load_store(ROOT)
    bad = [f"store/{i}.toml: {p}" for i, m in store.items() for p in problems(i, m)]
    names = [m.get("bot_name", "").lower() for m in store.values()]
    bad += [f"two bots are called {n!r}" for n in sorted({n for n in names if names.count(n) > 1})]
    if bad:
        sys.exit("\n".join(bad))
    text = json.dumps({"version": 1, "bots": [{"id": i, **m} for i, m in store.items()]}, ensure_ascii=False, indent=1) + "\n"
    index = ROOT / "store" / "index.json"
    if "--check" in sys.argv:
        if not index.exists() or index.read_text(encoding="utf-8") != text:
            sys.exit("store/index.json is out of date: run `python store/build.py` and commit it")
        print(f"{len(store)} bots, all fine")
        return
    index.write_text(text, encoding="utf-8")
    print(f"Wrote {index.relative_to(ROOT)}: {len(store)} bots")


if __name__ == "__main__":
    main()

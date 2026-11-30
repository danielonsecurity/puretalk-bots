"""Logs who talks in a room and how much (names and counts only, no message text).

    python examples/room_logger.py global_sfw_lounge
"""

import asyncio
import collections
import sys
import time

from puretalk import Client

ROOM = sys.argv[1] if len(sys.argv) > 1 else "global_sfw_lounge"
client = Client()
counts = collections.Counter()


@client.on_message
def count(msg):
    if msg.is_relay and msg.room == ROOM:
        counts[msg.sender] += 1


async def report():
    while True:
        await asyncio.sleep(60)
        top = ", ".join(f"{name}: {n}" for name, n in counts.most_common(5)) or "quiet"
        print(time.strftime("%H:%M"), top)


async def main():
    await client.start()
    await client.join(ROOM)
    asyncio.create_task(report())
    await client.run()


asyncio.run(main())

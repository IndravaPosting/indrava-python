import asyncio

from indrava import AsyncClient


async def main():
    client = AsyncClient()
    async for post in client.pages("posts.list", {"status": ["scheduled"]}):  # follows the cursor
        print(post["id"], post.get("scheduledAt"))


asyncio.run(main())

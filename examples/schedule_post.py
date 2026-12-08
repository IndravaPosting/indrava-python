"""Upload a picture and schedule a post with it. Usage: python schedule_post.py photo.jpg <channelId>"""

import sys

from indrava import Client

client = Client()
path, channel_id = sys.argv[1:3]
with open(path, "rb") as f:
    media = client.upload(f.read(), path.rsplit("/", 1)[-1], content_type="image/jpeg")
post = client.posts_save(
    {
        "action": "schedule",  # needs the posts:publish scope; "draft" does not
        "scheduledAt": "2027-01-31T09:00:00Z",
        "parts": [{"text": "Hello from the Python SDK", "mediaIds": [media["id"]]}],
        "targets": [{"channelId": channel_id}],
    },
    headers={"Idempotency-Key": "python-example-1"},  # a retry returns the same post
)
print(post)

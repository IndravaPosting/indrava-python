from indrava import Client

client = Client()  # reads INDRAVA_API_KEY
for channel in client.channels_list():
    print(channel["id"], channel.get("provider"), channel.get("name"))

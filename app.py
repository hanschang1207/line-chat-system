import os
import hmac
import hashlib
import base64
import requests

from flask import Flask, request, abort

app = Flask(__name__)

TOKEN = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
SECRET = os.environ["LINE_CHANNEL_SECRET"]


@app.get("/")
def home():
    return "LINE Chat System is running!"


@app.post("/webhook")
def webhook():
    body = request.get_data()

    digest = hmac.new(
        SECRET.encode("utf-8"),
        body,
        hashlib.sha256
    ).digest()

    expected = base64.b64encode(digest).decode()
    signature = request.headers.get(
        "X-Line-Signature", ""
    )

    if not hmac.compare_digest(signature, expected):
        abort(400)

    data = request.get_json()

    for event in data.get("events", []):
        if event.get("type") != "message":
            continue

        message = event.get("message", {})
        if message.get("type") != "text":
            continue

        user_text = message["text"]
        reply_token = event.get("replyToken")

        if not reply_token:
            continue

        response = requests.post(
            "https://api.line.me/v2/bot/message/reply",
            headers={
                "Authorization": f"Bearer {TOKEN}"
            },
            json={
                "replyToken": reply_token,
                "messages": [{
                    "type": "text",
                    "text": "收到：" + user_text
                }]
            },
            timeout=10
        )
        response.raise_for_status()

    return "OK", 200

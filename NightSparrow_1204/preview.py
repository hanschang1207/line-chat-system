"""Local demo only. Never deploy this entry point."""
import os
import secrets
import webbrowser
from pathlib import Path
from threading import Timer
from unittest.mock import Mock
from flask import request, session, jsonify, abort


def create_preview():
    os.environ.update(SCHEDULER_ENABLED="false", ENABLE_TIME_SIMULATION="true",
                      SESSION_COOKIE_SECURE="false", DB_PATH=str(Path(__file__).with_name("preview.sqlite3")),
                      FLASK_SECRET_KEY=secrets.token_urlsafe(32), ADMIN_PASSWORD=secrets.token_urlsafe(32),
                      LINE_CHANNEL_SECRET="", LINE_CHANNEL_ACCESS_TOKEN="")
    import app as server
    server.requests = Mock()
    app = server.app
    app.config["LOCAL_PREVIEW"] = True

    @app.before_request
    def local_only():
        if request.host.split(':')[0] not in ('localhost','127.0.0.1'):
            abort(403)
        if request.method == "POST" and request.headers.get('Origin') not in (None,request.host_url.rstrip('/')):
            abort(403)
        session['admin'] = True
        session.setdefault('csrf', secrets.token_urlsafe(16))

    @app.post('/preview-message')
    def preview_message():
        text = request.get_json()['text']
        with server.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            reply,offers = server.process_line_message(conn,"local-demo",text)
        server.notify_waitlist_offers(offers)
        return jsonify(reply=reply or "請輸入查詢、取消、候補或確認指令。")

    return app


if __name__ == '__main__':
    demo = create_preview()
    Timer(1.5, lambda: webbrowser.open('http://127.0.0.1:5050/reservation')).start()
    demo.run(host='127.0.0.1', port=5050, debug=False, use_reloader=False)

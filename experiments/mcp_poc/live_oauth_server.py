"""Explicit local-only launcher for the synthetic OAuth and MCP servers."""
import logging
from secrets import token_urlsafe
from threading import Thread

import uvicorn
from werkzeug.serving import WSGIRequestHandler, make_server

from auth_server import Store, build_server, digest
from oauth_poc import ISSUER, build_authorization_app


class QuietHandler(WSGIRequestHandler):
    # Do not log authorization URLs, callback parameters or login codes.
    def log_request(self, code="-", size="-"):
        pass


def main():
    logging.getLogger("authlib").setLevel(logging.WARNING)
    store = Store()
    codes = {user: token_urlsafe(24) for user in store.users}
    app = build_authorization_app(store, login_hashes={
        user: digest(code) for user, code in codes.items()
    })
    auth = make_server("127.0.0.1", 8767, app, threaded=True,
                       request_handler=QuietHandler)
    worker = Thread(target=auth.serve_forever, daemon=True)
    worker.start()
    try:
        print("Synthetic local experiment only. Never enter real account credentials.", flush=True)
        for user, code in codes.items():
            print(f"{user} temporary login code: {code}", flush=True)
        codes.clear()
        print("OAuth: 127.0.0.1:8767; MCP: 127.0.0.1:8766", flush=True)
        uvicorn.run(build_server(store, issuer=ISSUER).streamable_http_app(),
                    host="127.0.0.1", port=8766, access_log=False,
                    proxy_headers=False, log_level="warning")
    finally:
        auth.shutdown()
        auth.server_close()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()

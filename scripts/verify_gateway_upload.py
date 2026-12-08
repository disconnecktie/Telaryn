"""Exercise the built NGINX gateway with synthetic raw upload bodies."""
import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        remaining = int(self.headers["Content-Length"])
        size = remaining
        while remaining:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                raise RuntimeError("Truncated upload")
            remaining -= len(chunk)
        body = json.dumps({
            "path": self.path, "size": size,
            "approval": self.headers.get("X-Project-Import-Approval"),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def probe(path, size, expected):
    request = Request(
        "http://127.0.0.1:8080/api" + path,
        data=b"x" * size,
        headers={"Content-Type": "application/json", "X-Project-Import-Approval": "synthetic"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            assert response.status == expected
            assert json.load(response) == {"path": path, "size": size, "approval": "synthetic"}
    except HTTPError as error:
        assert error.code == expected, (path, size, error.code, expected)
    print(f"{path}: {size} bytes -> {expected}")


def verify_cryptoquote():
    from html.parser import HTMLParser

    class Assets(HTMLParser):
        def __init__(self):
            super().__init__()
            self.paths = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            path = attrs.get("src") if tag == "script" else attrs.get("href")
            if path and path.startswith("/cryptoquote/assets/"):
                self.paths.append(path)

    origin = "http://127.0.0.1:8080"
    with urlopen(origin + "/cryptoquote", timeout=10) as response:
        assert response.geturl() == origin + "/cryptoquote/"
        assert response.status == 200
        assert "no-cache" in response.headers.get("Cache-Control", "")
        html = response.read().decode()
    parser = Assets()
    parser.feed(html)
    assert any(path.endswith(".js") for path in parser.paths)
    for path in parser.paths:
        with urlopen(origin + path, timeout=10) as response:
            assert response.status == 200
            assert "immutable" in response.headers.get("Cache-Control", "")
            assert "text/html" not in response.headers.get("Content-Type", "")
            assert response.read()
    for path in ("/cryptoquote/assets/nonexistent.js", "/cryptoquote/nonexistent"):
        try:
            with urlopen(origin + path, timeout=10):
                raise AssertionError(f"Unexpected success: {path}")
        except HTTPError as error:
            assert error.code == 404
    with urlopen(origin + "/", timeout=10) as response:
        assert response.status == 200
        assert response.read().decode() != html
    print("Cryptoquote static routing and Telaryn root isolation passed")


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 18080), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    container = "telaryn-upload-gateway-test"
    try:
        subprocess.run([
            "docker", "run", "--detach", "--name", container, "--network", "host",
            "-e", "ATLAS_BACKEND_ORIGIN=http://127.0.0.1:18080",
            "telaryn-frontend:candidate",
        ], check=True)
        for _ in range(40):
            try:
                with urlopen("http://127.0.0.1:8080/healthz", timeout=1):
                    break
            except (URLError, TimeoutError):
                time.sleep(0.5)
        else:
            raise RuntimeError("Gateway not ready")
        verify_cryptoquote()
        for operation in ("preview", "apply"):
            path = f"/projects/import/{operation}"
            probe(path, 5 * 1024 * 1024, 200)
            probe(path, 20 * 1024 * 1024, 200)
            probe(path, 20 * 1024 * 1024 + 1, 413)
        probe("/projects/", 1024 * 1024 + 1, 413)
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=False)
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()

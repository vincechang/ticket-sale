import argparse
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .web import Application


class LocalServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="本機售票演練；預設數字皆為測試資料。")
    parser.add_argument("--db", default=".local/ticketing.sqlite3")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--capacity-a", default=3, type=int)
    parser.add_argument("--capacity-b", default=3, type=int)
    parser.add_argument("--cutoff", type=int, help="初始測試停售時刻（Unix 秒數）")
    args = parser.parse_args()
    if min(args.capacity_a, args.capacity_b) < 0:
        parser.error("測試配額不可為負數")
    try:
        app = Application(args.db, capacities=(args.capacity_a, args.capacity_b), cutoff=args.cutoff)
    except ValueError as error:
        parser.error(str(error))
    with make_server("127.0.0.1", args.port, app, server_class=LocalServer) as server:
        print(f"本機售票：http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

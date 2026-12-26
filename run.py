"""Friendly launcher for the Amamio Inventory & Sales System.

    python run.py                 # this computer only (http://localhost:5000)
    set "AMAMIO_HOST=0.0.0.0"     # Windows: also reachable from phones/tablets
    python run.py                 #   on the same Wi-Fi (debug mode is off)

Then sign in with one of the demo accounts (see README.md / the login page).
"""
import os
import socket
import sys

import db

if __name__ == "__main__":
    # `set AMAMIO_HOST=0.0.0.0 && python run.py` leaves a space at the end.
    host = (os.environ.get("AMAMIO_HOST") or "").strip() or "127.0.0.1"
    port = (os.environ.get("AMAMIO_PORT") or "").strip() or "5000"
    if not (port.isdigit() and 0 < int(port) < 65536):
        sys.exit("AMAMIO_PORT must be a number from 1 to 65535, not %r." % port)
    port = int(port)
    if not db.claim_data_folder():
        sys.exit("Amamio is already running on this data folder (%s).\n"
                 "Use the window that is open, or close it first." % db.DATA_DIR)
    try:
        from app import app
        import auth
        demo = auth.demo_accounts()
    except db.DataError as exc:
        sys.exit(str(exc))
    # The interactive debugger must never be reachable from the network.
    local = host in ("127.0.0.1", "localhost", "::1")
    debug = local and (os.environ.get("AMAMIO_DEBUG") or "1").strip() == "1"

    print("=" * 66)
    print(" AMAMIO FARM PRODUCTS — Inventory & Sales System")
    print(" Running on http://localhost:%d" % port)
    if host == "0.0.0.0":
        try:
            lan_ip = socket.gethostbyname(socket.gethostname())
            print(" Phones / tablets on the same Wi-Fi: http://%s:%d" % (lan_ip, port))
        except OSError:
            pass
    print("-" * 66)
    if demo and local:
        print(" Demo logins:")
        for label, username, password in demo:
            print("   %-25s %s / %s" % (label, username, password))
    elif demo:
        print(" ATTENTION: these accounts still have the password from the manual.")
        print(" Anyone on the network can use them. Users > Reset password:")
        print("   " + ", ".join(username for _, username, _ in demo))
    print("=" * 66)
    app.run(host=host, port=port, debug=debug)

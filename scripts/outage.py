"""Exercise a real restart on a throwaway loopback PostgreSQL cluster."""

import os
import secrets
import socket
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from fastapi.testclient import TestClient

from exp_platform.main import create_app

with TemporaryDirectory() as tmp:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    secret = secrets.token_hex(20)
    pw = Path(tmp) / "password"
    pw.write_text(secret)
    data = Path(tmp) / "db"
    subprocess.run(
        [
            "initdb",
            "-U",
            "probe",
            "-D",
            str(data),
            "-A",
            "scram-sha-256",
            "--pwfile",
            str(pw),
        ],
        check=True,
    )
    os.environ["EXP_DATABASE_URL"] = (
        f"postgresql+psycopg://probe:{secret}@127.0.0.1:{port}/postgres"
    )

    def ctl(cmd: str) -> None:
        subprocess.run(
            [
                "pg_ctl",
                "-D",
                str(data),
                "-l",
                tmp + "/log",
                "-w",
                cmd,
                *(
                    ["-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''"]
                    if cmd == "start"
                    else []
                ),
            ],
            check=True,
        )

    ctl("start")
    try:
        with TestClient(create_app()) as c:
            assert c.get("/readyz").status_code == 200
            ctl("stop")
            try:
                t = monotonic()
                codes = [
                    c.get("/healthz").status_code,
                    c.get("/readyz").status_code,
                    c.get(
                        "/v1/experiments", headers={"Authorization": "Bearer probe"}
                    ).status_code,
                ]
                elapsed = monotonic() - t
                print("outage", codes, elapsed)
                assert codes == [200, 503, 503] and elapsed < 5
            finally:
                ctl("start")
            assert c.get("/readyz").status_code == 200
            print("same application ready again")
    finally:
        ctl("stop")

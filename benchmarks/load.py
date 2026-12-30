"""Open-loop HTTP load. Arrivals follow the clock, not the server's replies.

Latency runs from the moment a request was due. When the server falls behind,
the wait shows up in the numbers instead of quietly lowering the request rate.
"""

import asyncio
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from time import perf_counter


@dataclass
class Result:
    rate: float
    seconds: float = 0
    latency: list[float] = field(default_factory=list)
    codes: Counter[int] = field(default_factory=Counter)

    def percentile(self, q: float) -> float:
        ranked = sorted(self.latency)
        return ranked[min(len(ranked) - 1, int(q * len(ranked)))]

    @property
    def failed(self) -> float:
        return 1 - self.codes[200] / sum(self.codes.values())

    def line(self) -> str:
        ms = " ".join(
            f"{name}={self.percentile(q) * 1000:.1f}ms"
            for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
        )
        done = sum(self.codes.values()) / self.seconds
        return (
            f"offered={self.rate:g}/s completed={done:.0f}/s {ms}"
            f" max={max(self.latency) * 1000:.0f}ms codes={dict(self.codes)}"
        )


def encode(method: str, path: str, token: str, body: object = None) -> bytes:
    data = b"" if body is None else json.dumps(body).encode()
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: bench\r\nAuthorization: Bearer {token}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n"
    )
    return head.encode() + data


class Client:
    def __init__(self, port: int) -> None:
        self.port = port

    async def open(self) -> "Client":
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        return self

    async def call(self, request: bytes) -> tuple[int, bytes]:
        self.writer.write(request)
        await self.writer.drain()
        head = (await self.reader.readuntil(b"\r\n\r\n")).lower()
        length = int(head.split(b"content-length:")[1].split(b"\r\n")[0])
        return int(head.split(b" ", 2)[1]), await self.reader.readexactly(length)

    def close(self) -> None:
        self.writer.close()


async def drive(
    port: int, requests: Sequence[bytes], rate: float, connections: int = 64
) -> Result:
    result = Result(rate)
    pending = iter(range(len(requests)))
    clients = await asyncio.gather(*(Client(port).open() for _ in range(connections)))
    start = perf_counter() + 0.1

    async def worker(client: Client) -> None:
        for i in pending:
            due = start + i / rate
            delay = due - perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            code, _ = await client.call(requests[i])
            result.latency.append(perf_counter() - due)
            result.codes[code] += 1
        client.close()

    await asyncio.gather(*(worker(c) for c in clients))
    result.seconds = perf_counter() - start
    return result

"""Passes connections from the review containers' closed networks on to the gateway, and nowhere else.

It stands on both networks, so it holds no secret and reads nothing: it only copies bytes to one fixed address.
"""
import asyncio
from collections import Counter

PER_CONTAINER = 24
IDLE = 660


async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while chunk := await asyncio.wait_for(source.read(65536), IDLE):
            sink.write(chunk)
            await asyncio.wait_for(sink.drain(), IDLE)
        if sink.can_write_eof():
            sink.write_eof()
    except (OSError, asyncio.TimeoutError):
        sink.close()


async def serve(listen: str, target: str) -> None:
    host, port = target.rsplit(":", 1)
    connected: Counter[str] = Counter()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        caller = writer.get_extra_info("peername")[0]
        if connected[caller] >= PER_CONTAINER:  # one container must not take the gateway away from the others
            writer.close()
            return
        connected[caller] += 1
        try:
            out_reader, out_writer = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 10)
            try:
                await asyncio.gather(copy(reader, out_writer), copy(out_reader, writer))
            finally:
                out_writer.close()
        except (OSError, asyncio.TimeoutError):
            pass  # the container sees a closed connection and tries again
        finally:
            connected[caller] -= 1
            writer.close()

    address, own_port = listen.rsplit(":", 1)
    server = await asyncio.start_server(handle, address, int(own_port))
    async with server:
        await server.serve_forever()

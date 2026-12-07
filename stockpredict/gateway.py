"""Expose the offline app on localhost without giving it an external route."""

import asyncio
from contextlib import suppress


async def copy(source, destination):
    while chunk := await source.read(65536):
        destination.write(chunk)
        await destination.drain()
    destination.write_eof()


async def forward(client, client_writer):
    upstream_writer = None
    tasks = []
    try:
        upstream, upstream_writer = await asyncio.open_connection('app', 8080)
        tasks = [asyncio.create_task(copy(client, upstream_writer)),
                 asyncio.create_task(copy(upstream, client_writer))]
        await asyncio.gather(*tasks)
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        for writer in (client_writer, upstream_writer):
            if writer:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()


async def main():
    server = await asyncio.start_server(forward, '0.0.0.0', 8080)
    async with server:
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())

"""Forward approved HTTPS tunnels from the AVBD bridge to Windows Clash."""

import argparse
import asyncio
import contextlib
import os
import re
import socket
import subprocess
import threading


WINDOWS_PROXY = ("127.0.0.1", 54392)
PORT = 54398
CONNECTION_LIMIT = 16
IDLE_SECONDS = 45


def windows_pipe():
    import msvcrt

    msvcrt.setmode(0, os.O_BINARY)
    msvcrt.setmode(1, os.O_BINARY)
    with socket.create_connection(WINDOWS_PROXY, timeout=5) as upstream:
        upstream.settimeout(IDLE_SECONDS)

        def upload():
            try:
                while chunk := os.read(0, 32768):
                    upstream.sendall(chunk)
                upstream.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        threading.Thread(target=upload, daemon=True).start()
        while chunk := upstream.recv(32768):
            remaining = memoryview(chunk)
            while remaining:
                remaining = remaining[os.write(1, remaining):]


def docker_ipv4(container, field):
    template = '{{with index .NetworkSettings.Networks "avbd_default"}}{{.' + field + '}}{{end}}'
    return subprocess.check_output(
        ["/usr/bin/docker", "inspect", "--format", template, container],
        text=True, timeout=3, stderr=subprocess.DEVNULL,
    ).strip()


def project_gateway():
    template = '{{if and (eq .Driver "bridge") (eq (index .Labels "com.docker.compose.project") "avbd")}}' \
               '{{range .IPAM.Config}}{{.Gateway}} {{end}}{{end}}'
    output = subprocess.check_output(
        ["/usr/bin/docker", "network", "inspect", "--format", template, "avbd_default"],
        text=True, timeout=5, stderr=subprocess.DEVNULL,
    )
    hosts = [host for host in output.split() if re.fullmatch(r"[0-9.]+", host)]
    if len(hosts) != 1:
        raise RuntimeError("Expected one IPv4 gateway on the AVBD Compose bridge")
    return hosts[0]


async def copy(reader, writer):
    while chunk := await asyncio.wait_for(reader.read(32768), IDLE_SECONDS):
        writer.write(chunk)
        await asyncio.wait_for(writer.drain(), IDLE_SECONDS)


async def relay(options):
    # Dedicate both sockets to this distro. The Docker socket additionally checks the exact container address.
    slots = asyncio.Semaphore(CONNECTION_LIMIT)

    async def connection(reader, writer):
        child = None
        try:
            source = writer.get_extra_info("peername")[0]
            local = writer.get_extra_info("sockname")[0]
            if local != "127.0.0.1":
                permitted = await asyncio.to_thread(docker_ipv4, options.container, "IPAddress")
                if not permitted or source != permitted:
                    return
            if slots.locked():
                return
            async with slots:
                header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                line = header.split(b"\r\n", 1)[0]
                match = re.fullmatch(rb"CONNECT ([a-zA-Z0-9.-]+):443 HTTP/1\.[01]", line)
                if not match or match[1].decode("ascii").lower() not in options.host:
                    writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
                child = await asyncio.create_subprocess_exec(
                    options.win_python, "-B", options.win_script, "windows-pipe",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                authority = match[1].lower() + b":443"
                child.stdin.write(b"CONNECT " + authority + b" HTTP/1.1\r\nHost: " + authority + b"\r\n\r\n")
                await child.stdin.drain()
                tasks = (asyncio.create_task(copy(reader, child.stdin)),
                         asyncio.create_task(copy(child.stdout, writer)))
                try:
                    _, waiting = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in waiting:
                        task.cancel()
                finally:
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                subprocess.SubprocessError):
            pass
        finally:
            if child:
                child.stdin.close()
                with contextlib.suppress(ProcessLookupError, asyncio.TimeoutError):
                    await asyncio.wait_for(child.wait(), 2)
                if child.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        child.kill()
                    await child.wait()
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    gateway = await asyncio.to_thread(project_gateway)
    if options.expected_gateway and gateway != options.expected_gateway:
        raise RuntimeError("AVBD gateway changed; verify the application proxy before restarting")
    addresses = gateway if options.docker_only else ("127.0.0.1", gateway)
    server = await asyncio.start_server(connection, addresses, options.port, limit=8192)
    async with server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("windows-pipe")
    config = modes.add_parser("relay")
    config.add_argument("--port", type=int, default=PORT)
    config.add_argument("--container", default="avbd-avdb-1")
    config.add_argument("--docker-only", action="store_true")
    config.add_argument("--expected-gateway")
    config.add_argument("--win-python", required=True)
    config.add_argument("--win-script", required=True)
    config.add_argument("--host", required=True, action="append")
    options = parser.parse_args()
    if options.mode == "windows-pipe":
        windows_pipe()
    else:
        asyncio.run(relay(options))


if __name__ == "__main__":
    main()

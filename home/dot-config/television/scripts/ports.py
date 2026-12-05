#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

CYAN = "\033[36m"
YELLOW = "\033[33m"
DIM = "\033[2m"
RESET = "\033[0m"
ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def paint(style: str, text: str) -> str:
    return f"{style}{text}{RESET}"


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


@dataclass
class Listener:
    protocol: str
    address: str
    port: int
    pid: int | None
    command: str
    user: str
    family: str
    scope: str


def run_command(command: list[str]) -> str:
    result = subprocess.run(
        command, capture_output=True, text=True, errors="replace", check=False,
    )
    if result.returncode != 0 and not result.stdout:
        return ""
    return result.stdout


def has_command(name: str) -> bool:
    return shutil.which(name) is not None


def platform_name() -> str | None:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return None


def truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + "…"


def home_label(path: str) -> str:
    return path.replace(str(Path.home()), "~")


def pid_text(listener: Listener) -> str:
    if listener.pid is None:
        return "-"
    return str(listener.pid)


def parse_pid(value: str) -> int | None:
    if not value or value == "-":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def parse_host_port(name: str) -> tuple[str, int] | None:
    name = strip_socket_name(name)
    if not name or "->" in name:
        return None
    host, port_text = split_host_port(name)
    if host is None or port_text in {"", "*"}:
        return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    if port <= 0:
        return None
    return host, port


def strip_socket_name(name: str) -> str:
    name = name.strip().removesuffix(" (LISTEN)")
    if name.startswith("TCP "):
        return name.removeprefix("TCP ")
    if name.startswith("UDP "):
        return name.removeprefix("UDP ")
    return name


def split_host_port(name: str) -> tuple[str | None, str]:
    if name.startswith("["):
        end = name.find("]:")
        if end == -1:
            return None, ""
        return name[1:end], name[end + 2 :]
    host, separator, port_text = name.rpartition(":")
    if not separator:
        return None, ""
    return host, port_text


def normalize_address(address: str) -> str:
    return address.strip("[]").split("%", 1)[0]


def listener_scope(address: str) -> str:
    host = normalize_address(address)
    if host in {"*", "0.0.0.0", "::", ""}:
        return "all"
    if host in {"127.0.0.1", "::1", "localhost"}:
        return "localhost"
    return "specific"


def display_address(listener: Listener) -> str:
    if listener.scope == "all":
        return "*"
    if listener.scope == "localhost":
        return "127.0.0.1"
    return normalize_address(listener.address)


def connect_host(listener: Listener) -> str:
    if listener.scope in {"all", "localhost"}:
        return "localhost"
    host = normalize_address(listener.address)
    if ":" in host:
        return f"[{host}]"
    return host


def family_from_type(file_type: str, address: str) -> str:
    if file_type in {"IPv4", "IPv6"}:
        return file_type
    host = normalize_address(address)
    if "." in host or host in {"*", "0.0.0.0"}:
        return "IPv4"
    return "IPv6"


def scope_marker(listener: Listener) -> str:
    if listener.scope == "all":
        return "★"
    if listener.scope == "localhost":
        return "●"
    return "○"


def colored_marker(listener: Listener) -> str:
    marker = scope_marker(listener)
    if listener.scope == "all":
        return paint(YELLOW, marker)
    return marker


def collapse_key(listener: Listener) -> tuple:
    location = listener.address if listener.scope == "specific" else listener.scope
    return listener.protocol, listener.port, listener.pid, location


def merge_pair(left: Listener, right: Listener) -> Listener:
    if left.family == right.family:
        return left
    return replace(left, family="dual")


def merge_listeners(listeners: list[Listener]) -> list[Listener]:
    merged: dict[tuple, Listener] = {}
    for listener in listeners:
        key = collapse_key(listener)
        existing = merged.get(key)
        if existing is None:
            merged[key] = listener
            continue
        merged[key] = merge_pair(existing, listener)
    return list(merged.values())


def sort_key(listener: Listener) -> tuple:
    protocol_rank = 0 if listener.protocol == "tcp" else 1
    pid = listener.pid if listener.pid is not None else 0
    return listener.port, protocol_rank, listener.scope, display_address(listener), pid


def make_listener(
    protocol: str,
    address: str,
    port: int,
    pid: int | None,
    command: str,
    user: str,
    file_type: str,
) -> Listener:
    return Listener(
        protocol=protocol.lower(),
        address=address,
        port=port,
        pid=pid,
        command=command or "?",
        user=user,
        family=family_from_type(file_type, address),
        scope=listener_scope(address),
    )


def parse_lsof(raw_output: str) -> list[Listener]:
    listeners: list[Listener] = []
    pid: int | None = None
    command = ""
    user = ""
    file_type = ""
    protocol = ""
    for line in raw_output.splitlines():
        if not line:
            continue
        code, value = line[0], line[1:]
        if code == "p":
            pid = parse_pid(value)
            command = ""
            user = ""
        elif code == "c":
            command = value
        elif code == "L":
            user = value
        elif code == "f":
            file_type = ""
            protocol = ""
        elif code == "t":
            file_type = value
        elif code == "P":
            protocol = value.lower()
        elif code == "n" and protocol in {"tcp", "udp"}:
            parsed = parse_host_port(value)
            if parsed is None:
                continue
            address, port = parsed
            listeners.append(
                make_listener(protocol, address, port, pid, command, user, file_type)
            )
    return listeners


def parse_ss_processes(text: str) -> list[tuple[str, int]]:
    return [
        (name, int(pid))
        for name, pid in re.findall(r'\("([^"]+)",pid=(\d+)', text)
    ]


def parse_ss_line(line: str, protocol: str) -> list[Listener]:
    parts = line.split()
    if len(parts) < 4:
        return []
    local = parts[3] if parts[0].upper() in {"LISTEN", "UNCONN", "UNCONNECTED"} else parts[0]
    parsed = parse_host_port(local)
    if parsed is None:
        return []
    address, port = parsed
    processes = parse_ss_processes(line)
    if not processes:
        return [make_listener(protocol, address, port, None, "?", "", "")]
    return [
        make_listener(protocol, address, port, pid, command, "", "")
        for command, pid in processes
    ]


def parse_ss(raw_output: str, protocol: str) -> list[Listener]:
    listeners: list[Listener] = []
    for line in raw_output.splitlines():
        listeners.extend(parse_ss_line(line, protocol))
    return listeners


def lsof_listeners(args: list[str]) -> list[Listener]:
    return parse_lsof(run_command(["lsof", "-nP", *args, "-F", "pcLnftP"]))


def load_lsof_listeners(mode: str) -> list[Listener]:
    listeners: list[Listener] = []
    if mode in {"tcp", "all"}:
        listeners.extend(lsof_listeners(["-iTCP", "-sTCP:LISTEN"]))
    if mode in {"udp", "all"}:
        listeners.extend(lsof_listeners(["-iUDP"]))
    return listeners


def load_linux_listeners(mode: str) -> list[Listener]:
    if has_command("ss"):
        return load_linux_ss(mode)
    return load_lsof_listeners(mode)


NETSTAT_PROCESS = re.compile(r"LISTEN(?:\s+\d+){4}\s+(.+):(\d+)\s")


def parse_netstat_address(local: str) -> tuple[str, int] | None:
    host, separator, port_text = local.rpartition(".")
    if not separator:
        return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    if port <= 0:
        return None
    return host, port


def parse_netstat_line(line: str) -> Listener | None:
    parts = line.split()
    if len(parts) < 6 or "LISTEN" not in line:
        return None
    proto = parts[0]
    if not proto.startswith("tcp"):
        return None
    parsed = parse_netstat_address(parts[3])
    if parsed is None:
        return None
    address, port = parsed
    family = "IPv6" if proto.endswith("6") else "IPv4"
    match = NETSTAT_PROCESS.search(line)
    command = match.group(1).strip() if match else "?"
    pid = int(match.group(2)) if match else None
    return make_listener("tcp", address, port, pid, command, "", family)


def load_netstat_tcp() -> list[Listener]:
    listeners: list[Listener] = []
    for line in run_command(["netstat", "-anv", "-p", "tcp"]).splitlines():
        listener = parse_netstat_line(line)
        if listener is not None:
            listeners.append(listener)
    return listeners


def load_linux_ss(mode: str) -> list[Listener]:
    listeners: list[Listener] = []
    if mode in {"tcp", "all"}:
        listeners.extend(parse_ss(run_command(["ss", "-H", "-tlnp"]), "tcp"))
    if mode in {"udp", "all"}:
        listeners.extend(parse_ss(run_command(["ss", "-H", "-ulnp"]), "udp"))
    return listeners


def load_listeners(mode: str) -> list[Listener]:
    platform = platform_name()
    if platform == "darwin":
        listeners = load_lsof_listeners(mode)
        if mode in {"tcp", "all"}:
            listeners.extend(load_netstat_tcp())
    elif platform == "linux":
        listeners = load_linux_listeners(mode)
    else:
        return []
    return sorted(merge_listeners(listeners), key=sort_key)


def format_display(listener: Listener) -> str:
    command = truncate(listener.command, 18)
    address = truncate(display_address(listener), 16)
    port = paint(CYAN, f"{listener.port:<5}")
    protocol = paint(DIM, f"{listener.protocol:<3}")
    pid = paint(DIM, pid_text(listener))
    return (
        f"{port} {colored_marker(listener)}  {protocol}  "
        f"{address:<16}  {command:<18}  {pid}"
    )


def list_entry(listener: Listener) -> str:
    return format_display(listener)


def parse_list_line(line: str) -> tuple[str, str, str, str] | None:
    parts = strip_ansi(line).split()
    if len(parts) < 5:
        return None
    port, _marker, protocol, address = parts[0], parts[1], parts[2], parts[3]
    return protocol, address, port, parts[-1]


def host_from_address(address: str) -> str:
    if address in {"*", "127.0.0.1", "localhost"}:
        return "localhost"
    if ":" in address and not address.startswith("["):
        return f"[{address}]"
    return address


def first_executable(paths: list[str]) -> str | None:
    skipped_suffixes = (".dylib", ".so", ".node")
    for path in paths:
        if path.endswith(skipped_suffixes) or ".plist-cache" in path:
            continue
        return path
    return paths[0] if paths else None


def parse_lsof_paths(raw_output: str) -> tuple[str | None, str | None]:
    cwd = None
    executables: list[str] = []
    kind = ""
    for line in raw_output.splitlines():
        if not line:
            continue
        code, value = line[0], line[1:]
        if code == "f":
            kind = value
        elif code == "n" and kind == "cwd":
            cwd = value
        elif code == "n" and kind == "txt":
            executables.append(value)
    return cwd, first_executable(executables)


def process_paths(pid: int) -> tuple[str | None, str | None]:
    proc = Path("/proc") / str(pid)
    if proc.exists():
        cwd = read_link(proc / "cwd")
        executable = read_link(proc / "exe")
        return cwd, executable
    return parse_lsof_paths(run_command([
        "lsof", "-a", "-p", str(pid), "-d", "cwd,txt", "-Fn",
    ]))


def read_link(path: Path) -> str | None:
    try:
        return os.readlink(path)
    except OSError:
        return None


def process_command(pid: int) -> str | None:
    cmdline = Path("/proc") / str(pid) / "cmdline"
    if cmdline.exists():
        raw = cmdline.read_bytes().replace(b"\x00", b" ").decode(errors="replace").strip()
        return raw or None
    output = run_command(["ps", "-ww", "-p", str(pid), "-o", "command="]).strip()
    return output or None


def process_snapshot(pid: int) -> str:
    output = run_command([
        "ps", "-ww", "-p", str(pid),
        "-o", "user,pid,ppid,state,%cpu,%mem,command",
    ]).strip()
    return output


def family_label(family: str) -> str:
    if family == "dual":
        return "IPv4 + IPv6"
    return family or "unknown"


def scope_label(scope: str) -> str:
    if scope == "all":
        return "all interfaces"
    if scope == "localhost":
        return "localhost"
    return "specific address"


def labeled(label: str, value: str | None) -> str | None:
    if not value:
        return None
    return f"{paint(CYAN, f'{label:<14}')} {value}"


def preview_scope(listener: Listener) -> str:
    text = scope_label(listener.scope)
    if listener.scope == "all":
        return paint(YELLOW, text)
    return text


def preview_lines(listener: Listener) -> list[str]:
    lines = [
        labeled("Port", str(listener.port)),
        labeled("Protocol", listener.protocol),
        labeled("Address", display_address(listener)),
        labeled("Scope", preview_scope(listener)),
        labeled("Family", family_label(listener.family)),
        labeled("Connect", f"{connect_host(listener)}:{listener.port}"),
        labeled("Process", listener.command),
        labeled("PID", pid_text(listener)),
        labeled("User", listener.user or None),
    ]
    return [line for line in lines if line]


def preview_process(pid: int) -> list[str]:
    cwd, executable = process_paths(pid)
    command = process_command(pid)
    snapshot = process_snapshot(pid)
    lines = [
        labeled("Executable", home_label(executable) if executable else None),
        labeled("CWD", home_label(cwd) if cwd else None),
        labeled("Command", home_label(command) if command else None),
    ]
    cleaned = [line for line in lines if line]
    if snapshot:
        title = "ps"
        cleaned.extend([
            "",
            paint(CYAN, title),
            paint(DIM, "-" * len(title)),
            snapshot,
        ])
    return cleaned


def find_listener(protocol: str, host: str, port: int, pid: int | None) -> Listener | None:
    for listener in load_listeners("all"):
        if listener.protocol != protocol or listener.port != port:
            continue
        if pid is not None and listener.pid != pid:
            continue
        if connect_host(listener) == host or display_address(listener) == host:
            return listener
    return None


def fallback_listener(protocol: str, host: str, port: int, pid: int | None) -> Listener:
    address = "*" if host == "localhost" else host.strip("[]")
    return Listener(
        protocol=protocol,
        address=address,
        port=port,
        pid=pid,
        command="?",
        user="",
        family="",
        scope=listener_scope(address),
    )


def http_url(host: str, port: str) -> str:
    return f"http://{host}:{port}"


def print_list(mode: str) -> int:
    for listener in load_listeners(mode):
        print(list_entry(listener))
    return 0


def print_preview(protocol: str, host: str, port_text: str, pid_text_value: str) -> int:
    port = int(port_text)
    pid = parse_pid(pid_text_value)
    listener = find_listener(protocol, host, port, pid)
    if listener is None:
        listener = fallback_listener(protocol, host, port, pid)
    lines = preview_lines(listener)
    if listener.pid is not None:
        extra = preview_process(listener.pid)
        if extra:
            lines.extend(["", *extra])
    print("\n".join(lines))
    return 0


def print_preview_line(line: str) -> int:
    parsed = parse_list_line(line)
    if parsed is None:
        print("Could not parse port line", file=sys.stderr)
        return 1
    protocol, address, port, pid = parsed
    return print_preview(protocol, host_from_address(address), port, pid)


def open_url(host: str, port: str) -> int:
    url = http_url(host, port)
    if sys.platform == "darwin":
        return subprocess.call(["open", url])
    if has_command("xdg-open"):
        return subprocess.call(["xdg-open", url])
    print(url)
    return 0


def open_line(line: str) -> int:
    parsed = parse_list_line(line)
    if parsed is None:
        print("Could not parse port line", file=sys.stderr)
        return 1
    _protocol, address, port, _pid = parsed
    return open_url(host_from_address(address), port)


def kill_pid(signal_number: int, pid_text_value: str) -> int:
    pid = parse_pid(pid_text_value)
    if pid is None:
        print("No process id for this socket", file=sys.stderr)
        return 1
    os.kill(pid, signal_number)
    return 0


def kill_line(signal_number: int, line: str) -> int:
    parsed = parse_list_line(line)
    if parsed is None:
        print("Could not parse port line", file=sys.stderr)
        return 1
    return kill_pid(signal_number, parsed[3])


def usage() -> str:
    return (
        "usage: ports.py list [tcp|udp|all] | preview PROTO HOST PORT PID "
        "| preview_line LINE | open HOST PORT | open_line LINE "
        "| kill SIGNAL PID | kill_line SIGNAL LINE"
    )


def main() -> int:
    if not platform_name():
        print("ports supports macOS and Linux", file=sys.stderr)
        return 1
    if len(sys.argv) < 2:
        print(usage(), file=sys.stderr)
        return 1
    return dispatch(sys.argv[1], sys.argv[2:])


def dispatch(action: str, args: list[str]) -> int:
    if action == "list":
        mode = args[0] if args else "tcp"
        if mode not in {"tcp", "udp", "all"}:
            print(usage(), file=sys.stderr)
            return 1
        return print_list(mode)
    if action == "preview" and len(args) >= 4:
        return print_preview(args[0], args[1], args[2], args[3])
    if action == "preview_line" and args:
        return print_preview_line(" ".join(args))
    if action == "open" and len(args) >= 2:
        return open_url(args[0], args[1])
    if action == "open_line" and args:
        return open_line(" ".join(args))
    if action == "kill" and len(args) >= 2:
        return kill_pid(int(args[0]), args[1])
    if action == "kill_line" and len(args) >= 2:
        return kill_line(int(args[0]), " ".join(args[1:]))
    print(usage(), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

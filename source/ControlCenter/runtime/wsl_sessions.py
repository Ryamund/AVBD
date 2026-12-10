"""Identify WSL-init's idle systemd login scaffolding before stopping the distro."""
import json
import pwd
import subprocess
from pathlib import Path


def query(*args):
    return subprocess.check_output(args, text=True, timeout=3).strip()


def argv(proc):
    return [part.strip() for part in (proc / "cmdline").read_bytes().split(b"\0") if part.strip()]


def idle_wsl_login(session):
    fields = dict(line.split("=", 1) for line in query(
        "loginctl", "show-session", session, "-p", "User", "-p", "Remote", "-p", "Leader",
        "-p", "Service", "-p", "Scope", "-p", "Type", "-p", "TTY").splitlines())
    if (fields["Remote"], fields["Service"], fields["Type"]) != ("no", "login", "tty"):
        return False
    leader = int(fields["Leader"])
    proc = Path("/proc", str(leader))
    parent = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1])
    if parent != 2 or Path("/proc/2/exe").readlink() != Path("/init"):
        return False
    login = argv(proc)
    account = pwd.getpwuid(int(fields["User"]))
    if ((proc / "exe").readlink() != Path("/bin/login").resolve()
            or not fields["TTY"].startswith("pts/") or login[:2] != [b"/bin/login", b"-f"]
            or login[2:] not in ([], [account.pw_name.encode()])):
        return False
    children = (proc / "task" / str(leader) / "children").read_text().split()
    if len(children) != 1:
        return False
    shell = Path("/proc", children[0])
    if ((shell / "exe").readlink() != Path(account.pw_shell).resolve()
            or argv(shell) != [("-" + Path(account.pw_shell).name).encode()]
            or (shell / "task" / children[0] / "children").read_text().strip()):
        return False
    scope = fields["Scope"]
    if scope != f"session-{session}.scope":
        return False
    group = query("systemctl", "show", scope, "-p", "ControlGroup", "--value")
    if group != f"/user.slice/user-{account.pw_uid}.slice/{scope}":
        return False
    base = Path("/sys/fs/cgroup" + group)
    members = {pid for table in base.rglob("cgroup.procs") for pid in table.read_text().split()}
    return members == {str(leader), children[0]}


def main():
    sessions = [row.split()[0] for row in query("loginctl", "list-sessions", "--no-legend", "--no-pager").splitlines()]
    external = [s for s in sessions if not idle_wsl_login(s)]
    # A background user service may outlive both its terminal and login scope.
    for table in Path("/sys/fs/cgroup/user.slice").glob("user-*.slice/user@*.service/**/cgroup.procs"):
        if table.parent.name != "init.scope" and table.read_text().strip():
            external.append(table.parent.name)
    print(json.dumps({"checked": True, "external": external, "sessions": sessions}))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Deploy Gigi's upgraded English-only AI stack (KittenTTS, Moonshine v2, Qwen3.5-0.8B VLM)
to a connected Orange Pi 5 Pro over SSH/SCP and run the on-robot upgrade script.

Usage:
    python tools/deploy_ai_stack.py --host 10.0.0.223
    python tools/deploy_ai_stack.py --host 10.0.0.223 --skip-models
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

LOCAL_ROOT = Path(__file__).resolve().parent.parent


def _run_remote(
    host: str, user: str, password: str, cmd: str, stream_output: bool = False
) -> tuple[int, str, str]:
    ssh_cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        f"{user}@{host}",
        cmd,
    ]
    if stream_output:
        res = subprocess.run(ssh_cmd)
        if res.returncode == 0:
            return 0, "", ""
        plink_cmd = ["plink", "-batch", "-pw", password, f"{user}@{host}", cmd]
        res2 = subprocess.run(plink_cmd)
        return res2.returncode, "", ""

    res = subprocess.run(ssh_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        plink_cmd = ["plink", "-batch", "-pw", password, f"{user}@{host}", cmd]
        res = subprocess.run(plink_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return res.returncode, res.stdout, res.stderr


def _copy_file(host: str, user: str, password: str, local_path: Path, remote_path: str) -> bool:
    scp_cmd = [
        "scp",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        str(local_path),
        f"{user}@{host}:{remote_path}",
    ]
    res = subprocess.run(scp_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        pscp_cmd = ["pscp", "-batch", "-pw", password, str(local_path), f"{user}@{host}:{remote_path}"]
        res = subprocess.run(pscp_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = res.returncode == 0
    print(f"  [file] {local_path.name} -> {remote_path}: {'OK' if ok else 'FAILED'}")
    if not ok:
        print(f"         stderr: {res.stderr.strip()}")
    return ok


def _copy_dir(host: str, user: str, password: str, local_dir: Path, remote_dir: str) -> bool:
    remote_norm = remote_dir.replace("\\", "/").rstrip("/")
    parent_remote = os.path.dirname(remote_norm)
    _run_remote(host, user, password, f"mkdir -p '{parent_remote}'")

    scp_cmd = [
        "scp",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-r",
        str(local_dir),
        f"{user}@{host}:{parent_remote}/",
    ]
    res = subprocess.run(scp_cmd)
    if res.returncode != 0:
        pscp_cmd = [
            "pscp",
            "-batch",
            "-pw", password,
            "-r",
            str(local_dir),
            f"{user}@{host}:{parent_remote}/",
        ]
        res = subprocess.run(pscp_cmd)
    ok = res.returncode == 0
    print(f"  [dir ] {local_dir.relative_to(LOCAL_ROOT)} -> {remote_dir}: {'OK' if ok else 'FAILED'}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy upgraded AI stack to Gigi (Orange Pi 5 Pro)")
    parser.add_argument("--host", default=os.getenv("ROBOT_IP", "10.0.0.223"))
    parser.add_argument("--user", default=os.getenv("ROBOT_USER", "orangepi"))
    parser.add_argument("--password", default=os.getenv("ROBOT_PASSWORD", "orangepi"))
    parser.add_argument("--remote-path", default=os.getenv("ROBOT_REMOTE_PATH", "/home/orangepi/Code/gigi"))
    parser.add_argument("--skip-models", action="store_true", help="Skip transferring large staged model folders")
    parser.add_argument("--skip-upgrade-script", action="store_true", help="Sync files only without running remote upgrade script")
    args = parser.parse_args()

    print(f"[*] Deploying Gigi upgraded AI stack to {args.user}@{args.host}:{args.remote_path}")

    # 1. Verify connectivity
    rc, out, err = _run_remote(args.host, args.user, args.password, "uname -a && free -h")
    if rc != 0:
        print(f"[!] Cannot connect to {args.user}@{args.host}: {err.strip()}")
        return 1
    print(out.strip())

    # 2. Sync code and Setup scripts
    print("\n[*] Syncing src/, Setup/, and pyproject.toml...")
    ok = True
    ok &= _copy_dir(args.host, args.user, args.password, LOCAL_ROOT / "src", f"{args.remote_path}/src")
    ok &= _copy_dir(args.host, args.user, args.password, LOCAL_ROOT / "Setup", f"{args.remote_path}/Setup")
    ok &= _copy_file(args.host, args.user, args.password, LOCAL_ROOT / "pyproject.toml", f"{args.remote_path}/pyproject.toml")

    # 3. Sync staged offline models
    if not args.skip_models:
        print("\n[*] Syncing staged offline models (~1.7 GB total; this may take 1-3 minutes)...")
        model_dirs = [
            LOCAL_ROOT / "Resources" / "kittentts",
            LOCAL_ROOT / "Resources" / "moonshine" / "en-small-streaming",
            LOCAL_ROOT / "Resources" / "qwen3.5-0.8b-rk3588",
        ]
        for mdir in model_dirs:
            if not mdir.exists():
                print(f"[!] Missing local staged directory: {mdir}")
                return 1
            rel = mdir.relative_to(LOCAL_ROOT).as_posix()
            ok &= _copy_dir(args.host, args.user, args.password, mdir, f"{args.remote_path}/{rel}")

    if not ok:
        print("[!] One or more file transfers failed.")
        return 1

    # 4. Normalize line endings & execute remote upgrade script
    print("\n[*] Normalizing shell script line endings on robot...")
    _run_remote(
        args.host,
        args.user,
        args.password,
        (
            f"sed -i 's/\\r$//' "
            f"{args.remote_path}/Setup/*.sh "
            f"{args.remote_path}/Setup/rkllm_vlm_server/*.sh && "
            f"chmod +x {args.remote_path}/Setup/*.sh {args.remote_path}/Setup/rkllm_vlm_server/*.sh"
        ),
    )

    if not args.skip_upgrade_script:
        print("\n[*] Running Setup/upgrade_ai_stack_orangepi.sh on robot...")
        rc, _, _ = _run_remote(
            args.host,
            args.user,
            args.password,
            f"cd {args.remote_path} && bash Setup/upgrade_ai_stack_orangepi.sh",
            stream_output=True,
        )
        if rc != 0:
            print(f"[!] Remote upgrade script exited with code {rc}")
            return rc

    print("\n[SUCCESS] Deployment complete!")
    return 0


if __name__ == "__main__":
    sys.exit(main())

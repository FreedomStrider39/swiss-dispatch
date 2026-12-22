"""Apply the branded LX Dispatch auth email templates to Supabase.

Requires a Supabase personal access token (create one at
https://supabase.com/dashboard/account/tokens) supplied as SUPABASE_ACCESS_TOKEN
in the environment or .env. The project ref is derived from SUPABASE_URL.

Usage:
    .\\.venv\\Scripts\\python.exe scripts\\configure_supabase_email.py --dry-run
    .\\.venv\\Scripts\\python.exe scripts\\configure_supabase_email.py
    .\\.venv\\Scripts\\python.exe scripts\\configure_supabase_email.py --auto-confirm

--auto-confirm also disables the email verification requirement
(mailer_autoconfirm = true) so new pilots can sign in immediately.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = ROOT / "supabase" / "email-templates"
API = "https://api.supabase.com/v1"


def _load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("SUPABASE_URL", "SUPABASE_ACCESS_TOKEN"):
        if os.getenv(key):
            values[key] = os.environ[key]
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure Supabase LX Dispatch email templates")
    parser.add_argument("--dry-run", action="store_true", help="show the payload without calling Supabase")
    parser.add_argument("--auto-confirm", action="store_true", help="also disable email confirmation requirement")
    parser.add_argument("--enable-confirm", action="store_true", help="also require email confirmation again")
    parser.add_argument("--site-url", default="", help="optional Auth Site URL override (e.g. GitHub Pages landing page)")
    args = parser.parse_args()

    env = _load_env()
    project_url = (env.get("SUPABASE_URL") or "").rstrip("/")
    token = (env.get("SUPABASE_ACCESS_TOKEN") or "").strip()
    if not project_url:
        print("SUPABASE_URL is missing in .env", file=sys.stderr)
        return 2
    host = project_url.split("://", 1)[-1]
    ref = host.split(".", 1)[0]

    confirm_html = (TEMPLATE_DIR / "confirm-signup.html").read_text(encoding="utf-8")
    reset_html = (TEMPLATE_DIR / "reset-password.html").read_text(encoding="utf-8")
    payload: dict = {
        "mailer_subjects_confirmation": "Confirm your LX Dispatch pilot account",
        "mailer_templates_confirmation_content": confirm_html,
        "mailer_subjects_recovery": "Reset your LX Dispatch password",
        "mailer_templates_recovery_content": reset_html,
    }
    if args.auto_confirm:
        payload["mailer_autoconfirm"] = True
    if args.enable_confirm:
        payload["mailer_autoconfirm"] = False
    if args.site_url:
        payload["site_url"] = args.site_url.rstrip("/") + "/"

    if args.dry_run:
        preview = {k: (f"<{len(v)} chars>" if isinstance(v, str) and len(v) > 200 else v) for k, v in payload.items()}
        print(f"Project ref: {ref}")
        print(json.dumps(preview, indent=2))
        return 0
    if not token:
        print(
            "SUPABASE_ACCESS_TOKEN is missing. Create a personal access token at "
            "https://supabase.com/dashboard/account/tokens and add it to .env.",
            file=sys.stderr,
        )
        return 2

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    config_url = f"{API}/projects/{ref}/config/auth"
    with httpx.Client(timeout=30.0) as client:
        current = client.get(config_url, headers=headers)
        if current.status_code >= 400:
            print(f"Could not read Auth config ({current.status_code}): {current.text[:300]}", file=sys.stderr)
            return 1
        existing = current.json() if isinstance(current.json(), dict) else {}
        # Only send fields this project actually exposes in its Auth config.
        send = {k: v for k, v in payload.items() if k in existing or k in (
            "mailer_subjects_confirmation", "mailer_templates_confirmation_content",
            "mailer_subjects_recovery", "mailer_templates_recovery_content",
        )}
        if args.auto_confirm or args.enable_confirm:
            send["mailer_autoconfirm"] = bool(payload["mailer_autoconfirm"])
        if args.site_url:
            send["site_url"] = payload["site_url"]
        response = client.patch(config_url, headers=headers, json=send)
        if response.status_code >= 400:
            print(f"Supabase rejected the update ({response.status_code}): {response.text[:500]}", file=sys.stderr)
            return 1
        print(f"Updated Supabase Auth email settings for project {ref}: {', '.join(send.keys())}")
        if args.auto_confirm:
            print("Email verification is now disabled (mailer_autoconfirm = true).")
        elif args.enable_confirm:
            print("Email verification is now required again (mailer_autoconfirm = false).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

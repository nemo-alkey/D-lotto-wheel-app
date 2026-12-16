#!/usr/bin/env python3
"""
alert.py — Check the latest draw against all wheels and send alerts on wins.

Usage:
    python3 alert.py --email you@example.com
    python3 alert.py --email you@example.com --draw "11,12,17,22,28,32" --pb 3
    python3 alert.py --email you@example.com --sms +64212345678 --dry-run

Environment variables for email (via .env or export):
    SMTP_SERVER     Default: smtp.gmail.com
    SMTP_PORT       Default: 587
    SMTP_USERNAME   Your email address (e.g. you@gmail.com)
    SMTP_PASSWORD   App password (not your regular password)
    SMTP_FROM       From address (defaults to SMTP_USERNAME)

--------------------------------------------------
Setting up Gmail with an App Password
--------------------------------------------------
1. Enable 2-Factor Authentication at https://myaccount.google.com/security
2. Go to https://myaccount.google.com/apppasswords
3. Generate an app password for "Mail" and copy the 16-char code
4. Export it:

       export SMTP_USERNAME="you@gmail.com"
       export SMTP_PASSWORD="abcd efgh ijkl mnop"

   Or add to ~/.bashrc / ~/.profile:

       export SMTP_USERNAME="you@gmail.com"
       export SMTP_PASSWORD="abcd efgh ijkl mnop"

--------------------------------------------------
Cron job (runs Wed & Sat after draws ~7:30pm NZT)
--------------------------------------------------
   # Email only
   30 19 * * 3,6 cd /path/to/lotto-wheel-app && python3 alert.py --email you@example.com >> alert.log 2>&1

   # Email + SMS (requires Twilio setup — see send_sms placeholder)
   30 19 * * 3,6 cd /path/to/lotto-wheel-app && python3 alert.py --email you@example.com --sms +64212345678 >> alert.log 2>&1

The cron runs at 7:30 PM NZT — results are usually published by ~7:20 PM.
"""

import argparse
import os
import smtplib
import sys
from email.message import EmailMessage

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lotto_wheels import WHEELS, load_draws, score_wheel
from powerball_rules import POWERBALL_MAX_NEW

# ---------------------------------------------------------------------------
# Scoring — official division rules (C2b, audit 2026-12-15)
# ---------------------------------------------------------------------------
# The previous private DIVISIONS scoring (score_ticket / check_wheel) had no
# "6 main without PB" tier (an exact jackpot match alerted as $0 when the PB
# missed), mislabelled 5+PB as Div 2, and ignored the bonus ball and rule era.
# Scoring now goes through lotto_wheels.score_wheel ->
# prize_calculator.get_prize_for_matches / resolve_divisions — the same
# official, era-aware model as the CLI and the API.


def check_draw(
    draw_nums: list[int],
    draw_pb: int,
    draw_date: str,
    draw_bonus: int | None = None,
) -> list[tuple[str, dict]]:
    """Run all wheels against a draw with official scoring.

    Returns a list of (wheel_name, score_wheel result dict). ``draw_date``
    selects the rule era ("Custom" or empty means the current rules);
    ``draw_bonus`` enables bonus-upgrade divisions (Div 2/4/6, and
    post-2026-09-16 Div 8) when given.
    """
    era_date = draw_date if draw_date and draw_date != "Custom" else None
    results = []
    for name in WHEELS:
        result = score_wheel(
            name, draw_nums, draw_pb, draw_bonus=draw_bonus, draw_date=era_date
        )
        results.append((name, result))
    return results


# ---------------------------------------------------------------------------
# Messaging
# ---------------------------------------------------------------------------


def build_message(
    results: list[tuple[str, dict]],
    draw_nums: list[int],
    draw_pb: int,
    draw_date: str,
) -> str:
    """Build the alert body text."""
    lines = []
    lines.append("=" * 50)
    lines.append("  NZ Lotto Powerball — Wheel Alert")
    lines.append("=" * 50)
    lines.append("")
    lines.append(f"  Draw:  {', '.join(f'{n:02d}' for n in draw_nums)}  |  PB {draw_pb}")
    if draw_date:
        lines.append(f"  Date:  {draw_date}")
    lines.append("")

    any_win = False
    grand_total = 0
    for name, result in results:
        lines.append(f"  [{name}]")
        total_prize = result["total_prize"]
        if total_prize > 0:
            any_win = True
            grand_total += total_prize
            for d in result["divisions"]:
                lines.append(
                    f"         {d['division']}: {d['winners']} × "
                    f"${d['prize_per_ticket']:>6,.0f} = ${d['total']:>8,.0f}"
                )
            lines.append("         ─────────────────────────────────")
            lines.append(f"         Total: ${total_prize:>8,.0f}")
        else:
            lines.append("         No winning tickets")
        lines.append("")

    if any_win:
        lines.append(f"  >>> Grand total: ${grand_total:>8,.0f} <<<")
    else:
        lines.append("  No winning wheels for this draw.")

    lines.append("")
    lines.append("-" * 50)
    lines.append("  Lotto Wheel Alert System")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Email (smtplib)
# ---------------------------------------------------------------------------


def send_email(recipient: str, subject: str, body: str) -> None:
    """Send an email via SMTP (STARTTLS). Configure via env vars."""
    server = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", 587))
    username = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    from_addr = os.environ.get("SMTP_FROM", username)

    if not username or not password:
        print("Error: SMTP_USERNAME and SMTP_PASSWORD environment variables " "must be set.")
        sys.exit(1)

    msg = EmailMessage()
    msg.set_content(body)
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = recipient

    with smtplib.SMTP(server, port) as smtp:
        smtp.starttls()
        smtp.login(username, password)
        smtp.send_message(msg)


# ---------------------------------------------------------------------------
# SMS (Twilio placeholder)
# ---------------------------------------------------------------------------

TWILIO_ENABLED = False  # Set to True and install twilio package to enable

try:
    if TWILIO_ENABLED:
        from twilio.rest import Client
    else:
        Client = None
except ImportError:
    Client = None  # Twilio not installed — SMS falls through to placeholder


def send_sms(recipient: str, message: str) -> None:
    """Send an SMS via Twilio (placeholder unless configured)."""
    if Client is not None and TWILIO_ENABLED:
        account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
        auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
        from_number = os.environ.get("TWILIO_FROM")
        if not all([account_sid, auth_token, from_number]):
            print(
                "SMS: Twilio not configured — set TWILIO_ACCOUNT_SID, "
                "TWILIO_AUTH_TOKEN, TWILIO_FROM"
            )
            return
        client = Client(account_sid, auth_token)
        client.messages.create(
            body=message,
            from_=from_number,
            to=recipient,
        )
        print(f"SMS sent to {recipient}")
    else:
        print(f"[SMS placeholder] Would send to {recipient}: {message[:120]}...")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check the latest draw against all wheels and send alerts.",
    )
    parser.add_argument(
        "--email",
        help="Recipient email address",
    )
    parser.add_argument(
        "--sms",
        help="Recipient phone number for SMS (requires Twilio setup)",
    )
    parser.add_argument(
        "--draw",
        help="Custom draw: 6 comma-separated numbers (use with --pb)",
        metavar="n1,n2,n3,n4,n5,n6",
    )
    parser.add_argument(
        "--pb",
        type=int,
        help=f"Powerball for custom draw (1–{POWERBALL_MAX_NEW})",
        metavar="N",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print results without sending anything",
    )
    args = parser.parse_args()

    if not args.dry_run and not args.email and not args.sms:
        print("Provide at least one of --email or --sms (or --dry-run to preview).")
        sys.exit(1)

    # --- Resolve draw ---
    if args.draw:
        try:
            draw_nums = [int(x.strip()) for x in args.draw.split(",")]
            if (
                len(draw_nums) != 6
                or len(set(draw_nums)) != 6
                or any(n < 1 or n > 40 for n in draw_nums)
            ):
                raise ValueError
        except ValueError:
            print("Error: --draw must be 6 unique comma-separated numbers 1–40.")
            sys.exit(1)
        # Custom draws have no date, so validate against the current rules.
        if args.pb is None or not (1 <= args.pb <= POWERBALL_MAX_NEW):
            print(f"Error: --pb is required and must be 1–{POWERBALL_MAX_NEW} when using --draw.")
            sys.exit(1)
        draw_pb = args.pb
        draw_date = "Custom"
        draw_bonus = None
    else:
        draws = load_draws()
        if not draws:
            print("No draws in database.")
            sys.exit(1)
        draw_nums, draw_pb, draw_bonus, draw_date = draws[-1]

    # --- Check ---
    results = check_draw(draw_nums, draw_pb, draw_date, draw_bonus=draw_bonus)
    total_all = sum(r[1]["total_prize"] for r in results)

    if total_all > 0:
        subject = f"Lotto Alert: ${total_all:,.0f} won!"
    else:
        subject = "Lotto Alert: No wins this draw"

    body = build_message(results, draw_nums, draw_pb, draw_date)

    if args.dry_run:
        print(body)
        return

    if args.email:
        send_email(args.email, subject, body)
        print(f"Email sent to {args.email}")

    if args.sms:
        send_sms(
            args.sms,
            f"Lotto: ${total_all:,.0f} won" if total_all > 0 else "Lotto: No wins",
        )


if __name__ == "__main__":
    main()

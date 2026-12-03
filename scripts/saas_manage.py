"""Operator commands for the SaaS database (never the owner's doomscroller.db).

    python scripts/saas_manage.py seed-catalog
    python scripts/saas_manage.py grant-admin owner@gmail.com   # before or after their first Google sign-in
    python scripts/saas_manage.py invite friend@gmail.com --add # print an invite link (no email is sent)
    python scripts/saas_manage.py grant someone@example.com 60 --note "Support goodwill"
    python scripts/saas_manage.py set-plan someone@example.com studio
    python scripts/saas_manage.py promo LAUNCH50 --percent 50 --max 100 --days 30
    python scripts/saas_manage.py promo WELCOME20 --credits 20 --max 500
    python scripts/saas_manage.py bmc-map plan creator --level-id 123456 --bmc-amount 3.25 --bmc-currency USD --url https://buymeacoffee.com/you/membership
    python scripts/saas_manage.py bmc-map pack pack-m --extra-id 98765 --url https://buymeacoffee.com/you/e/98765
    python scripts/saas_manage.py rzp-map plan creator --interval month --plan-id plan_XXXX   # docs/saas/razorpay.md
    python scripts/saas_manage.py rzp-plans [--create --yes]   # Razorpay plans for every on-sale plan price (dry run)
    python scripts/saas_manage.py dodo-map pack pack-m --product-id pdt_XXXX   # docs/saas/dodo.md
    python scripts/saas_manage.py dodo-products [--create --yes]   # Dodo products for every price Dodo charges (dry run)
    python scripts/saas_manage.py claims                  # Buy Me a Coffee payments not yet matched to an account
    python scripts/saas_manage.py claim CLAIM_ID someone@example.com   # credit one to a verified account
    python scripts/saas_manage.py import-waitlist waitlist-202611270130.csv --dry-run   # the edge /waitlist-admin/export.csv
    python scripts/saas_manage.py import-waitlist waitlist-202611270130.csv --invite 50 --out invites.csv
    python scripts/saas_manage.py import-waitlist --outstanding --out invites.csv     # re-export unredeemed invites
    python scripts/saas_manage.py init-prod               # persistent SAAS_SECRET_KEY into .env.saas (never printed)
    python scripts/saas_manage.py backup [--keep 14] [--dir D:\\backups] [--offsite]   # --offsite: also upload it,
                                                              # encrypted, to the website (exit 3 if only that failed)
    python scripts/saas_manage.py restore-offsite --list [--kit recovery-kit.txt]
    python scripts/saas_manage.py restore-offsite [--id ID] --out restored.db [--env-out .env.saas] [--replace]
    python scripts/saas_manage.py mail-test you@example.com   # e.g. Gmail: SAAS_SMTP_HOST=smtp.gmail.com, port 587,
                                                              # SAAS_SMTP_USER/FROM = the address, PASSWORD = an App Password
    python scripts/saas_manage.py render-status [--json]     # render backend, targets, runs in flight, fallbacks
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DOOMSCROLLER_ENV_FILE"] = ""
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def env_file_path() -> Path | None:
    """The SaaS env file (SAAS_ENV_FILE, default .env.saas), absolute; relative names are repo-relative."""
    name = os.environ.get("SAAS_ENV_FILE", ".env.saas")
    if not name:
        return None
    p = Path(name).expanduser()
    return p if p.is_absolute() else ROOT / p


# saas.config reads SAAS_ENV_FILE relative to the working directory; pin it so `cd` doesn't matter.
if env_file_path() is not None:
    os.environ["SAAS_ENV_FILE"] = str(env_file_path())


def init_prod(path: Path) -> None:
    """Write a new persistent SAAS_SECRET_KEY into the SaaS env file. Never prints it; never overwrites one."""
    import re
    import secrets

    if path.resolve() == (ROOT / ".env").resolve():
        raise SystemExit("refusing to write the owner's .env; point SAAS_ENV_FILE at .env.saas")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if any(re.match(r"\s*SAAS_SECRET_KEY\s*=\s*\S", line) for line in lines):
        raise SystemExit(f"SAAS_SECRET_KEY is already set in {path}; not overwriting it (a new key signs everyone "
                         "out, breaks signed links and makes stored 2FA secrets unreadable).")
    lines = [line for line in lines if not re.match(r"\s*SAAS_SECRET_KEY\s*=", line)]
    lines.append(f"SAAS_SECRET_KEY={secrets.token_urlsafe(48)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    print(f"Wrote a new SAAS_SECRET_KEY to {path} (not shown). Keep a private copy of this file: losing the key "
          "signs everyone out and makes stored 2FA secrets unreadable. Set SAAS_ENV=prod there too.")


def _user(db, email: str):
    from saas.auth import service
    from saas.models.core import User

    u = db.query(User).filter(User.email == service.normalise_email(email)).one_or_none()
    if u is None:
        raise SystemExit(f"no user {email}")
    return u


def settings_url(path: str) -> str:
    from saas.config import settings

    return settings.public_url.rstrip("/") + path


def _invite_link(db, email: str, *, add: bool) -> str:
    """Issue (or reuse) a waitlist invite for `email` and return the link to send. Never emails anything."""
    from sqlalchemy import or_

    from saas.auth import service
    from saas.common import utcnow
    from saas.config import settings
    from saas.models.waitlist import WaitlistEntry
    from saas.security import disposable
    from saas.waitlist import service as wl

    if settings.launch_mode != "waitlist":
        return f"launch_mode={settings.launch_mode}: no invite needed, anyone can sign up at {settings_url('/signup')}"
    email = service.normalise_email(email)
    canon = disposable.canonical(email)
    entry = (db.query(WaitlistEntry).filter(or_(WaitlistEntry.email == email, WaitlistEntry.email_canonical == canon))
             .order_by(WaitlistEntry.seq).first())
    if entry is None:
        if not add:
            raise SystemExit(f"{email} is not on the waitlist; pass --add to add and invite them")
        now = utcnow()
        entry = WaitlistEntry(email=email, email_canonical=canon, status="confirmed", seq=wl._next_seq(db),
                              referral_code=wl._new_referral_code(db), confirmed_at=now, created_at=now,
                              updated_at=now, notes="added by saas_manage.py invite")
        entry.rank_key = wl._rank_key(entry)
        db.add(entry)
        db.flush()
    if entry.status == "removed":
        raise SystemExit(f"{email} was removed from the waitlist; restore them in the admin panel first")
    if entry.status == "joined":
        return f"{email} already has an account: they sign in at {settings_url('/login')}"
    if entry.status != "invited" or (entry.invite_expires_at and entry.invite_expires_at < utcnow()):
        wl.invite(db, entry, send=False)
    return (f"{wl.invite_url(entry)}\n(for {entry.email}; it works only with the Google account for that address, "
            f"until {entry.invite_expires_at:%Y-%m-%d})")


def _restore_offsite(args) -> int:
    """restore-offsite: list, or download + verify + decrypt one backup into a new file. Never prints the key or token.

    Runs before init_db, so it works on a fresh machine with nothing but the code and a recovery kit."""
    from saas.jobs import offsite

    try:
        kit = offsite.parse_kit(Path(args.kit)) if args.kit else None
        c = offsite.creds(kit)
        if not c.url or len(c.token) < offsite.MIN_TOKEN or not c.key_text:
            raise offsite.OffsiteError("need the site address, token and key: pass --kit recovery-kit.txt, or run "
                                       "where .env.saas has them")
        mine = offsite.key_id(c.key)
        if args.list:
            rows = offsite.remote_list(c)
            if not rows:
                print("The site holds no completed backups.")
            for r in rows:
                note = "" if r.get("key_id") == mine else "  (another key)"
                print(f"{r['id']}  made {r.get('created_at')}  stored {r.get('completed_at')}  "
                      f"{int(r.get('size') or 0):,} bytes{note}")
            return 0
        if not args.out:
            raise offsite.OffsiteError("give --out <path> (or --list)")
        res = offsite.restore(out=Path(args.out), c=c, backup_id=args.id, replace=args.replace,
                              env_out=Path(args.env_out) if args.env_out else None)
    except offsite.OffsiteError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    print(f"restored {res['id']} (made {res['created_at']}) to {res['out']}")
    print(f"integrity_check: {res['integrity']}; {res['rows']:,} rows in {len(res['tables'])} tables, matching the "
          "backup's own counts")
    if res.get("set_aside"):
        print(f"the file that was there is kept as {res['set_aside']}")
    if args.env_out:
        print(f"settings file: {res['env_written']}")
    return 0


def _rzp_mode() -> str:
    from saas.config import settings

    return "live" if settings.razorpay_key_id.startswith("rzp_live_") else "test"


def _rzp_plans(db, *, create: bool) -> int:
    """Every on-sale plan price in a currency Razorpay charges (SAAS_PAYMENT_PROVIDER_INR / _DEFAULT), with its
    Razorpay plan: mapped, or (create) made through POST /v1/plans at exactly our price and mapped."""
    from saas.billing import catalog, providers
    from saas.models.billing import Plan, Price

    currencies = {c for (c,) in db.query(Price.currency).distinct() if catalog.provider_name_for(c) == "razorpay"}
    if not currencies:
        raise SystemExit("Razorpay takes no currency: set SAAS_PAYMENT_PROVIDER_INR=razorpay (docs/saas/razorpay.md)")
    rzp = providers.RazorpayProvider()
    if create and not rzp.configured():
        raise SystemExit("set SAAS_RAZORPAY_KEY_ID and SAAS_RAZORPAY_KEY_SECRET first")
    mode = _rzp_mode()  # test-mode plans don't exist in live mode: a plan mapped in the other mode counts as missing
    plans = {p.slug: p for p in db.query(Plan).filter(Plan.active.is_(True), Plan.published.is_(True),
                                                      Plan.public.is_(True)) if catalog.on_sale(p.slug)}
    rows = (db.query(Price).filter(Price.item_kind == "plan", Price.active.is_(True), Price.interval.in_(("month", "year")),
                                   Price.currency.in_(sorted(currencies)), Price.item_slug.in_(sorted(plans)))
            .order_by(Price.item_slug, Price.interval, Price.currency, Price.tier).all())
    missing = 0
    for row in rows:
        what = (f"{row.item_slug} {row.interval} {row.currency}/{row.tier} "
                f"{catalog.format_amount(row.amount_minor, row.currency)}")
        refs = row.provider_refs or {}
        have = refs.get("razorpay_plan_id") if refs.get("razorpay_plan_mode", mode) == mode else None
        if have:
            print(f"{what}: {have}")
            continue
        missing += 1
        if not create:
            print(f"{what}: not mapped (would create)")
            continue
        plan_id = rzp.create_plan(period="monthly" if row.interval == "month" else "yearly", amount_minor=row.amount_minor,
                                  currency=row.currency, name=f"{plans[row.item_slug].name} ({row.interval}ly)",
                                  notes={"price_id": row.id, "tier": row.tier})
        row.provider_refs = {**refs, "razorpay_plan_id": plan_id, "razorpay_plan_mode": mode}
        db.commit()  # each plan is mapped as soon as it exists, so a later failure never orphans it
        print(f"{what}: created {plan_id}")
    if missing and not create:
        print(f"dry run: {missing} to create; run again with --create --yes")
    return 0


def _dodo_key(row) -> str | None:
    """Which provider_refs key holds this price's Dodo product: a 30-day pass is a one-time product of its own."""
    from saas.billing import catalog

    if row.item_kind == "plan" and catalog.plan_billing(row.currency) == "pass":
        return "dodo_pass_product_id" if row.interval == "month" else None  # a pass has no yearly price
    return "dodo_product_id"


def _dodo_store(row, key: str, product_id: str) -> None:
    from saas.config import settings

    refs = row.provider_refs or {}
    if refs.get("dodo_mode") != settings.dodo_env:  # test-mode products don't exist in live mode, and the reverse
        refs = {k: v for k, v in refs.items() if not k.startswith("dodo_")}
    row.provider_refs = {**refs, key: product_id, "dodo_mode": settings.dodo_env}


def _dodo_products(db, *, create: bool) -> int:
    """Every on-sale plan price and published pack price in a currency Dodo charges (SAAS_PAYMENT_PROVIDER_DEFAULT /
    _INR), with its Dodo product: mapped, or (create) made through POST /products at exactly our price and mapped."""
    from saas.billing import catalog, providers
    from saas.config import settings
    from saas.models.billing import Pack, Plan, Price

    currencies = {c for (c,) in db.query(Price.currency).distinct() if catalog.provider_name_for(c) == "dodo"}
    if not currencies:
        raise SystemExit("Dodo takes no currency: set SAAS_PAYMENT_PROVIDER_DEFAULT=dodo (docs/saas/dodo.md)")
    dodo = providers.DodoProvider()
    if create and not dodo.configured():
        raise SystemExit("set SAAS_DODO_API_KEY first")
    names = {("plan", p.slug): f"{p.name} plan" for p in db.query(Plan).filter(
        Plan.active.is_(True), Plan.published.is_(True), Plan.public.is_(True)) if catalog.on_sale(p.slug)}
    names.update({("pack", k.slug): f"{k.name} of clip credits"
                  for k in db.query(Pack).filter(Pack.active.is_(True), Pack.published.is_(True))})
    rows = (db.query(Price).filter(Price.active.is_(True), Price.currency.in_(sorted(currencies)))
            .order_by(Price.item_kind, Price.item_slug, Price.interval, Price.currency, Price.tier).all())
    missing = 0
    for row in rows:
        key = _dodo_key(row)
        if (row.item_kind, row.item_slug) not in names or key is None:
            continue
        billing = catalog.plan_billing(row.currency) if row.item_kind == "plan" else ""
        what = (f"{row.item_kind} {row.item_slug} {row.interval} {row.currency}/{row.tier} "
                f"{catalog.format_amount(row.amount_minor, row.currency)}")
        refs = row.provider_refs or {}
        have = refs.get(key) if refs.get("dodo_mode") == settings.dodo_env else None
        if have:
            print(f"{what}: {have}")
            continue
        missing += 1
        if not create:
            print(f"{what}: not mapped (would create)")
            continue
        name = names[(row.item_kind, row.item_slug)]
        if row.item_kind == "plan":
            name += f" ({catalog.plan_label(billing, row.interval)})"
        product_id = dodo.create_product(name=name, amount_minor=row.amount_minor, currency=row.currency,
                                         interval=row.interval if billing == "subscription" else None,
                                         metadata={"price_id": row.id, "tier": row.tier})
        _dodo_store(row, key, product_id)
        db.commit()  # each product is mapped as soon as it exists, so a later failure never orphans it
        print(f"{what}: created {product_id}")
    if missing and not create:
        print(f"dry run: {missing} to create; run again with --create --yes")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SaaS operator commands")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed-catalog")
    for name in ("grant-admin", "make-admin"):  # make-admin: the old name, same command
        p = sub.add_parser(name, help="make this (Google) email an admin, even before its first sign-in")
        p.add_argument("email")
    p = sub.add_parser("invite", help="print a waitlist invite link for this email (nothing is emailed)")
    p.add_argument("email")
    p.add_argument("--add", action="store_true", help="put them on the waitlist first if they aren't on it")
    p = sub.add_parser("grant"); p.add_argument("email"); p.add_argument("minutes", type=int)  # noqa: E702
    p.add_argument("--note", default="Admin grant")
    p = sub.add_parser("set-plan"); p.add_argument("email"); p.add_argument("slug")  # noqa: E702
    p = sub.add_parser("promo"); p.add_argument("code")  # noqa: E702
    p.add_argument("--credits", type=int, default=0); p.add_argument("--percent", type=int, default=0)  # noqa: E702
    p.add_argument("--max", type=int, default=None); p.add_argument("--days", type=int, default=None)  # noqa: E702
    p.add_argument("--first-purchase-only", action="store_true")
    p = sub.add_parser("bmc-map"); p.add_argument("kind", choices=["plan", "pack"]); p.add_argument("slug")  # noqa: E702
    p.add_argument("--interval", choices=["month", "year"], default="month")
    p.add_argument("--level-id"); p.add_argument("--level-name"); p.add_argument("--extra-id")  # noqa: E702
    p.add_argument("--url"); p.add_argument("--currency", default=None)  # noqa: E702  (default: SAAS_DEFAULT_CURRENCY)
    p.add_argument("--bmc-amount", help="what the BMC page charges, in major units, e.g. 3.25")
    p.add_argument("--bmc-currency", help="the BMC page's currency, e.g. USD (BMC accounts default to USD)")
    p = sub.add_parser("rzp-map", help="store a Razorpay plan id on a plan price (Razorpay subscriptions)")
    p.add_argument("kind", choices=["plan"]); p.add_argument("slug")  # noqa: E702
    p.add_argument("--interval", choices=["month", "year"], default="month")
    p.add_argument("--plan-id", required=True, help="plan_... from Razorpay Dashboard > Subscriptions > Plans")
    p.add_argument("--currency", default="INR"); p.add_argument("--tier", default="default")  # noqa: E702
    p = sub.add_parser("rzp-plans", help="list (or with --create --yes, create and map) the Razorpay plans for every "
                                         "on-sale plan price Razorpay charges")
    p.add_argument("--create", action="store_true"); p.add_argument("--yes", action="store_true")  # noqa: E702
    p = sub.add_parser("dodo-map", help="store a Dodo product id on a price (docs/saas/dodo.md)")
    p.add_argument("kind", choices=["plan", "pack"]); p.add_argument("slug")  # noqa: E702
    p.add_argument("--interval", choices=["month", "year"], default="month", help="plans only")
    p.add_argument("--product-id", required=True, help="pdt_... from Dodo Dashboard > Products")
    p.add_argument("--currency", default="USD"); p.add_argument("--tier", default="default")  # noqa: E702
    p = sub.add_parser("dodo-products", help="list (or with --create --yes, create and map) the Dodo products for "
                                             "every price Dodo charges")
    p.add_argument("--create", action="store_true"); p.add_argument("--yes", action="store_true")  # noqa: E702
    sub.add_parser("claims")
    p = sub.add_parser("claim"); p.add_argument("claim_id"); p.add_argument("email")  # noqa: E702
    p = sub.add_parser("import-waitlist", help="upsert the edge waitlist export; optionally issue invites")
    p.add_argument("csv", nargs="?", help="the CSV from the edge /waitlist-admin/export.csv")
    p.add_argument("--invite", type=int, default=0, help="invite the top N un-invited people by position")
    p.add_argument("--include-flagged", action="store_true", help="also import entries the edge flagged")
    p.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    p.add_argument("--outstanding", action="store_true", help="export every issued, unredeemed invite")
    p.add_argument("--out", help="write the invites CSV here instead of printing it")
    sub.add_parser("init-prod", help="generate a persistent SAAS_SECRET_KEY into the SaaS env file")
    p = sub.add_parser("backup", help="SQLite online backup of the SaaS database")
    p.add_argument("--keep", type=int, default=None); p.add_argument("--dir")  # noqa: E702
    p.add_argument("--offsite", action="store_true", help="also upload it, encrypted, to the website (saas/jobs/offsite.py)")
    p = sub.add_parser("restore-offsite", help="download, check and decrypt an off-site backup into a new file")
    p.add_argument("--list", action="store_true", help="list the backups the website holds")
    p.add_argument("--id", help="which backup (default: the newest)")
    p.add_argument("--out", help="where to write the database (never the live one unless --replace and the app is stopped)")
    p.add_argument("--env-out", help="also write the backed-up .env.saas here")
    p.add_argument("--kit", help="read the site address, token and key from this recovery kit instead of .env.saas")
    p.add_argument("--replace", action="store_true", help="replace an existing --out/--env-out (the old file is kept)")
    p = sub.add_parser("mail-test", help="send one test email with the configured SMTP settings")
    p.add_argument("to")
    p = sub.add_parser("render-status", help="render backend, targets, runs in flight and fallbacks (no GitHub calls)")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "init-prod":
        path = env_file_path()
        if path is None:
            raise SystemExit("SAAS_ENV_FILE is empty; set it to the env file to write (default .env.saas)")
        init_prod(path)
        return 0
    if args.cmd == "backup":
        from saas.jobs import backup

        try:
            out = backup.run_backup(dest=Path(args.dir) if args.dir else None, keep=args.keep)
        except backup.BackupError as exc:
            raise SystemExit(str(exc))
        print(f"backup written: {out}")
        if args.offsite:
            from saas.jobs import offsite

            res = offsite.run_once(force=True, snapshot=out)
            if res.get("id"):
                print(f"off-site copy stored: {res['id']} ({res['size']} bytes encrypted; the site keeps "
                      f"{res.get('kept')})")
            else:
                print(f"OFF-SITE COPY NOT STORED: {res.get('error') or res.get('skipped')}", file=sys.stderr)
                return 3
        return 0
    if args.cmd == "restore-offsite":
        return _restore_offsite(args)
    if args.cmd == "mail-test":
        from saas.auth import mailer
        from saas.config import settings

        ok, detail = mailer.send_test(args.to)
        print(f"{'OK' if ok else 'FAILED'}: {detail} (from {settings.smtp_from or settings.support_email})")
        return 0 if ok else 1

    from saas.billing import catalog, ledger
    from saas.common import utcnow
    from saas.db import init_db, session_scope

    init_db()
    if args.cmd == "render-status":
        import json as _json

        from saas.render import status as render_status

        with session_scope() as db:
            snap = render_status.snapshot(db)
        print(_json.dumps(snap, indent=1) if args.json else render_status.text(snap))
        return 1 if snap["problems"] else 0
    with session_scope() as db:
        if args.cmd == "seed-catalog":
            print({**catalog.seed_catalog(db), "retired_features_removed_from": catalog.retire_features(db)})
        elif args.cmd in ("grant-admin", "make-admin"):
            from saas.auth import policy, service

            try:
                u, created = service.provision_admin(db, args.email)
            except ValueError as exc:
                raise SystemExit(str(exc))
            how = "Continue with Google" if policy.google_only() else "sign in (Google, or email and password)"
            print(f"{u.email} is an admin{' (no account yet: it is claimed at their first Google sign-in)' if created else ''}.")
            print(f"To open the admin panel: {how} as {u.email} at {settings_url('/login')}, turn on two-factor in "
                  f"Settings ({settings_url('/app/settings')}), then open {settings_url('/admin')}. Each later "
                  "sign-in asks for the 2FA code.")
        elif args.cmd == "invite":
            print(_invite_link(db, args.email, add=args.add))
        elif args.cmd == "grant":
            u = _user(db, args.email)
            if args.minutes > 0:
                ledger.grant(db, u.id, args.minutes, kind="admin_adjust", note=args.note,
                             idempotency_key=f"cli:{uuid.uuid4().hex}")
            elif args.minutes < 0:
                ledger.debit(db, u.id, -args.minutes, kind="admin_adjust", note=args.note,
                             idempotency_key=f"cli:{uuid.uuid4().hex}")
            print(f"{u.email}: balance {ledger.balance(db, u.id)}")
        elif args.cmd == "set-plan":
            u = _user(db, args.email)
            if catalog.get_plan(db, args.slug) is None:
                raise SystemExit(f"no plan {args.slug}")
            u.plan_slug = args.slug
            print(f"{u.email}: plan {args.slug}")
        elif args.cmd == "promo":
            from saas.models.billing import PromoCode

            if bool(args.credits) == bool(args.percent):
                raise SystemExit("give exactly one of --credits or --percent")
            db.add(PromoCode(code=args.code.upper(), kind="credits" if args.credits else "percent_off",
                             credits=args.credits, percent_off=args.percent, max_redemptions=args.max,
                             applies_to="any" if args.credits else "pack",
                             first_purchase_only=args.first_purchase_only,
                             expires_at=utcnow() + timedelta(days=args.days) if args.days else None))
            print(f"promo {args.code.upper()} created")
        elif args.cmd == "bmc-map":
            from saas.config import settings
            from saas.models.billing import Price

            interval = args.interval if args.kind == "plan" else "once"
            row = (db.query(Price).filter_by(item_kind=args.kind, item_slug=args.slug, interval=interval,
                                             currency=(args.currency or settings.default_currency).upper(),
                                             tier="default").one_or_none())
            if row is None:
                raise SystemExit("no matching default-tier price; seed the catalog or add the price first")
            refs = dict(row.provider_refs or {})
            if bool(args.bmc_amount) != bool(args.bmc_currency):
                raise SystemExit("give --bmc-amount and --bmc-currency together")
            if args.bmc_amount:
                from saas.billing.bmc import to_minor

                refs["bmc_amount_minor"] = to_minor(args.bmc_amount, args.bmc_currency)
                refs["bmc_currency"] = args.bmc_currency.upper()
            for k, v in (("bmc_level_id", args.level_id), ("bmc_level_name", args.level_name),
                         ("bmc_extra_id", args.extra_id), ("bmc_url", args.url)):
                if v:
                    refs[k] = v
            row.provider_refs = refs
            print(f"{args.kind} {args.slug}: {refs}")
        elif args.cmd == "rzp-map":
            from saas.models.billing import Price

            if not args.plan_id.startswith("plan_"):
                raise SystemExit("a Razorpay plan id starts with plan_")
            row = (db.query(Price).filter_by(item_kind="plan", item_slug=args.slug, interval=args.interval,
                                             currency=args.currency.upper(), tier=args.tier).one_or_none())
            if row is None:
                raise SystemExit("no matching price; seed the catalog or add the price first")
            row.provider_refs = {**(row.provider_refs or {}), "razorpay_plan_id": args.plan_id,
                                 "razorpay_plan_mode": _rzp_mode()}
            print(f"plan {args.slug} {args.interval} {row.currency}/{row.tier}: {row.provider_refs} (the Razorpay plan "
                  f"must charge exactly {catalog.format_amount(row.amount_minor, row.currency)} a {args.interval})")
        elif args.cmd == "rzp-plans":
            return _rzp_plans(db, create=args.create and args.yes)
        elif args.cmd == "dodo-map":
            from saas.models.billing import Price

            if not args.product_id.startswith("pdt_"):
                raise SystemExit("a Dodo product id starts with pdt_")
            row = (db.query(Price).filter_by(item_kind=args.kind, item_slug=args.slug,
                                             interval=args.interval if args.kind == "plan" else "once",
                                             currency=args.currency.upper(), tier=args.tier).one_or_none())
            key = _dodo_key(row) if row is not None else None
            if key is None:
                raise SystemExit("no matching price (a 30-day pass has monthly prices only); seed the catalog first")
            _dodo_store(row, key, args.product_id)
            print(f"{args.kind} {args.slug} {row.interval} {row.currency}/{row.tier}: {row.provider_refs} (the Dodo "
                  f"product must charge exactly {catalog.format_amount(row.amount_minor, row.currency)}, tax "
                  "exclusive)")
        elif args.cmd == "dodo-products":
            return _dodo_products(db, create=args.create and args.yes)
        elif args.cmd == "claims":
            from saas.models.billing import PendingClaim

            for c in db.query(PendingClaim).filter(PendingClaim.status.in_(("pending", "unmatched"))) \
                    .order_by(PendingClaim.created_at):
                print(f"{c.id}  {c.status:9}  {c.event_type:24}  {c.email}  {c.reason}  {c.created_at:%Y-%m-%d}")
        elif args.cmd == "claim":
            from saas.billing import bmc
            from saas.models.billing import PendingClaim

            c = db.get(PendingClaim, args.claim_id)
            u = _user(db, args.email)
            if c is None or c.status not in ("pending", "unmatched") or u.email_verified_at is None:
                raise SystemExit("claim not open, or that account is not verified")
            result, detail = bmc.handle(db, c.event_type, dict(c.payload or {}), user=u)
            if result in ("processed", "duplicate"):
                c.status, c.claimed_by, c.claimed_at = "claimed", u.id, utcnow()
            print(result, detail)
        elif args.cmd == "import-waitlist":
            from saas.auth import waitlist_bridge as bridge

            if not args.csv and not args.outstanding:
                raise SystemExit("give the export CSV, or --outstanding")
            if args.csv:
                stats = bridge.import_rows(db, bridge.read_export(args.csv), include_flagged=args.include_flagged)
                print("import:", stats, file=sys.stderr)
            invites = bridge.issue_invites(db, args.invite) if args.invite else []
            if args.outstanding:
                invites = bridge.outstanding_invites(db)
            if args.dry_run:
                db.rollback()
                print(f"dry run: nothing written; would invite {len(invites)}: "
                      + ", ".join(r["email"] for r in invites), file=sys.stderr)
            elif invites or args.out:
                text = bridge.invites_csv(invites)
                if args.out:
                    Path(args.out).write_text(text, encoding="utf-8", newline="")
                    print(f"{len(invites)} invites written to {args.out}", file=sys.stderr)
                else:
                    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Flask CLI commands: flask create-admin | set-password | purge-expired"""
from __future__ import annotations

import click
from flask import Flask

from . import sessions
from .audit import log_activity
from .extensions import db
from .models import User
from .security import normalize_email, password_problem, valid_email


def register(app: Flask) -> None:
    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.option("--name", prompt=True)
    @click.option("--password", envvar="ADMIN_PASSWORD", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_admin(email, name, password):
        """Create (or promote) an administrator. The password may also come from $ADMIN_PASSWORD."""
        email = normalize_email(email)
        if not valid_email(email):
            raise click.ClickException("Invalid email address.")
        user = db.session.scalar(db.select(User).where(User.email == email))
        if user is not None:
            user.role, user.active = "admin", True
            action = "promoted to administrator"
        else:
            problem = password_problem(password, email, name)
            if problem:
                raise click.ClickException(problem)
            user = User(email=email, name=name.strip(), role="admin")
            user.set_password(password)
            db.session.add(user)
            action = "created"
        db.session.flush()
        log_activity("cli_create_admin", email, user=None, actor="cli")
        db.session.commit()
        click.echo(f"Administrator {email} {action}.")

    @app.cli.command("set-password")
    @click.option("--email", prompt=True)
    @click.option("--password", envvar="NEW_PASSWORD", prompt=True, hide_input=True, confirmation_prompt=True)
    def set_password(email, password):
        """Reset a user's password (and clear any lockout)."""
        user = db.session.scalar(db.select(User).where(User.email == normalize_email(email)))
        if user is None:
            raise click.ClickException("No such user.")
        problem = password_problem(password, user.email, user.name)
        if problem:
            raise click.ClickException(problem)
        user.set_password(password)
        user.failed_logins, user.locked_until = 0, None
        sessions.end_all(user.id)  # force a fresh sign-in everywhere
        log_activity("cli_set_password", user.email, user=None, actor="cli")
        db.session.commit()
        click.echo("Password updated.")

    @app.cli.command("purge-expired")
    def purge_expired_cmd():
        """Delete result files of expired jobs. Run this daily (cron / scheduler)."""
        from .services import purge_expired
        click.echo(f"Removed {purge_expired()} expired result file(s).")

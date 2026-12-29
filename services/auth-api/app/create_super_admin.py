"""
Creates the first super_admin. Works only once, further ones are created by a super_admin.

  docker compose exec auth-api python create_super_admin.py
"""
from __future__ import annotations

import sys
from getpass import getpass

import passwords
from bus import Rejected, Unavailable, command

email = input("E-mail: ")
name = input("Name: ")
password = getpass("Password (not shown): ")
problem = passwords.problem_with(password, email)
if problem:
    sys.exit(problem)
if getpass("Repeat the password: ") != password:
    sys.exit("The passwords are different.")
try:
    command("uretos.user.command.create_first_admin", "system", {
        "email": email, "name": name, "password_hash": passwords.hash_password(password),
    }, "uretos.user.event.first_admin_created", "uretos.user.event.create_first_admin_failed")
except Rejected as e:
    sys.exit(e.reason)
except Unavailable:
    sys.exit("uretOS does not answer. Are RabbitMQ and user-command-service running?")
print("super_admin created.")

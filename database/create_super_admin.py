"""Interactive, local-only provisioning for the first ParkWise Super Admin."""

from getpass import getpass

from database.db import initialize_db
from modules.auth import provision_super_admin


def main():

    initialize_db()
    full_name = input("Super Admin full name: ").strip()
    email = input("Super Admin email: ").strip()
    password = getpass("Super Admin password (minimum 8 characters): ")
    confirm_password = getpass("Confirm password: ")

    if password != confirm_password:
        raise SystemExit("Passwords do not match. No changes were made.")

    user_id = provision_super_admin(full_name, email, password)
    print(f"Super Admin account {user_id} is ready.")


if __name__ == "__main__":
    main()

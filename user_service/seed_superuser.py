import argparse
import os

from app import app, build_user, db


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--login", default="admin")
    parser.add_argument("--name", default="Superuser")
    parser.add_argument("--password", default=os.environ.get("SEED_PASSWORD"))
    args = parser.parse_args()
    if not args.password:
        parser.error("--password or SEED_PASSWORD is required")
    with app.app_context():
        try:
            user = build_user({"login": args.login, "name": args.name, "password": args.password,
                               "role": "administrator", "is_superuser": "true"})
        except ValueError as error:
            parser.error(str(error))
        db.session.add(user)
        db.session.commit()
        print("Superuser %s created (%s)." % (user.login, user.id))


if __name__ == "__main__":
    main()

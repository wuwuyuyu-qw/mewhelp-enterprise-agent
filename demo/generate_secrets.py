"""Create local demo credentials without emitting them or replacing existing files."""
import argparse
import os
from pathlib import Path
import secrets

SECRET_NAMES = ("mysql_root", "mysql_app", "alice", "operator")


def create(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or (os.name == "posix" and directory.stat().st_mode & 0o077):
        raise ValueError("Use a private directory owned by the current user.")
    for name in SECRET_NAMES:
        path = directory / name
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                out.write(secrets.token_urlsafe(32) + "\n")
        except FileExistsError:
            if (path.is_symlink() or not path.is_file()
                    or (os.name == "posix" and path.stat().st_mode & 0o077)):
                raise ValueError(f"Unsafe credential file: {name}") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path,
                        default=Path(os.environ.get("DEMO_SECRETS_DIR", ".demo/secrets")))
    create(parser.parse_args().directory)
    print("Local demo credential files are ready.")

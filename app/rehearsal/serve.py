"""Start one isolated Linux router on a private Unix socket; no public listener."""
import os
from pathlib import Path
import sys


def main():
    root = Path(os.environ["REHEARSAL_STATE_ROOT"])
    if (not root.is_absolute() or root.resolve()!=root or not root.is_dir() or root.stat().st_mode & 0o077
            or (root/".env").exists() or not (root/"lab-auth.sqlite").is_file()):
        raise SystemExit("private rehearsal directory required (0700, no .env)")
    env = {key:os.environ[key] for key in ("REHEARSAL_STATE_ROOT","REHEARSAL_DATABASE_URL","REHEARSAL_DATABASE_TARGET")}
    endpoint = "http://127.0.0.1:9"
    env.update(HOME=str(root), AUTH_DB_PATH=str(root/"lab-auth.sqlite"), CHAT_MODEL="fixture", CHAT_API_KEY="unused",
               CHAT_BASE_URL=endpoint, EMBED_API_KEY="unused", RERANK_API_KEY="unused",
               EMBED_BASE_URL=endpoint,RERANK_BASE_URL=endpoint,MILVUS_URI=endpoint,
               DATABASE_URL="mysql+asyncmy://disabled@127.0.0.1:9/disabled")
    source = str(Path(__file__).resolve().parents[2])
    os.chdir(root)
    os.umask(0o077)
    script = ("import sys; sys.path.insert(0,sys.argv[1]); import uvicorn; "
              "uvicorn.run('app.rehearsal.api:create_app',factory=True,uds='api.sock',access_log=False)")
    os.execve(sys.executable,[sys.executable,"-I","-B","-c",script,source],env)


if __name__ == "__main__":
    main()

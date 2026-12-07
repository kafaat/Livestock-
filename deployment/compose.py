"""One explicit local Compose selection. No persisted processes are managed by this wrapper."""
import argparse
import os
from pathlib import Path
import subprocess


def command(profile, action, environment, backend="sqlite", oidc=False):
    allowed = {"standalone","integrated","tracking","lab","bootstrap"}
    if profile not in allowed or action not in {"up","build","config","ps","down","run"}:
        raise ValueError("Unsupported profile or action.")
    if environment.get("COMPOSE_PROFILES") or environment.get("COMPOSE_FILE"):
        raise ValueError("Unset COMPOSE_PROFILES and COMPOSE_FILE. Select one deployment explicitly.")
    if (profile == "bootstrap") != (action == "run"):
        raise ValueError("Use run for the explicit bootstrap profile.")
    paths = Path(__file__).resolve().parent
    executable = environment.get("LIVESTOCK_COMPOSE_BIN")
    prefix = [str(Path(executable).resolve())] if executable else ["docker","compose"]
    argv = [*prefix,"-p","livestock-v6-local","-f",str(paths/"compose.yaml")]
    if profile in {"integrated","bootstrap"}:
        argv.extend(("-f",str(paths/f"compose.{profile}.yaml")))
    if backend == "postgres":
        if profile == "bootstrap":
            raise ValueError("Use the explicit owner CLI for PostgreSQL bootstrap.")
        argv.extend(("-f",str(paths/"compose.postgres.yaml")))
    elif backend != "sqlite":
        raise ValueError("Unknown backend.")
    if oidc:
        if profile == "bootstrap":
            raise ValueError("OIDC settings apply to regular services.")
        argv.extend(("-f",str(paths/"compose.oidc.yaml")))
    argv += ["--profile",profile,action]
    if action == "up":
        argv += ["-d","--wait"]
    elif action == "run":
        argv += ["--rm","bootstrap"]
    return argv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",choices=["standalone","integrated","tracking","lab","bootstrap"])
    parser.add_argument("action",choices=["up","build","config","ps","down","run"])
    parser.add_argument("--backend",choices=("sqlite","postgres"),default="sqlite")
    parser.add_argument("--oidc",action="store_true",help="Include confidential-client OIDC configuration for Access.")
    args=parser.parse_args()
    env=os.environ.copy()
    if args.action!="config":
        if env.get("DOCKER_CONTEXT") not in (None,"","default") or (
                env.get("DOCKER_HOST") and not env["DOCKER_HOST"].startswith("unix://")):
            parser.error("Choose a local Unix Docker endpoint for this deployment.")
        env.pop("DOCKER_CONTEXT",None)
        if not env.get("DOCKER_HOST"):
            runtime=Path(env.get("XDG_RUNTIME_DIR","/run/user/"+str(os.getuid())))/"docker.sock"
            env["DOCKER_HOST"]="unix://"+str(runtime if runtime.exists() else "/var/run/docker.sock")
    selected=command(args.profile,args.action,env,args.backend,args.oidc)
    if args.action=="up":
        base=selected[:selected.index("up")]
        running=subprocess.run([*base,"ps","--services","--status","running","--orphans=true"],
                               env=env,capture_output=True,text=True)
        allowed=subprocess.run([*base,"config","--services"],env=env,capture_output=True,text=True)
        if running.returncode or allowed.returncode:
            parser.error("Unable to verify this local project's running profile.")
        if set(running.stdout.splitlines())-set(allowed.stdout.splitlines()):
            parser.error("Stop the previously active profile before starting this selection.")
    return subprocess.call(selected,env=env)


if __name__ == "__main__":
    raise SystemExit(main())

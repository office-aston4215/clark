#!/usr/bin/env bash
# Shipped into /opt/clark-db by the sync_files step and run there as root (no Windows drive
# mounts needed). `provision` installs and configures what is missing (idempotent, run by setup);
# `start` (re)starts the stack, run by setup and by the supervisor's stack watchdog; anything else
# runs `supabase "$@"` in /opt/clark-db.
set -euo pipefail

PROJECT_DIR=/opt/clark-db
# Linux-only PATH: WSL appends the Windows PATH, where Docker Desktop's docker.exe (or any other
# Windows tool) would otherwise shadow or fake the distro's own binaries.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
# Pinned CLI; hashes copied from the v3.5.0 release's checksums.txt.
# Keep in step with SUPABASE_CLI_VERSION in stack.py.
SUPABASE_CLI_VERSION=3.5.0
SUPABASE_CLI_SHA256_AMD64=bde26c74b368a8f564e931fd2094c1549405ed62e047e42238eb8e38a9fa869c
SUPABASE_CLI_SHA256_ARM64=d2f9dff3c7f26f90f886df4ea5d9c3db49a9695a4df9a43c3582542c8c5187b8
# WSL2 distros share one network namespace, and another distro on this PC runs its own dockerd.
# The daemon that starts last rewrites DOCKER-FORWARD with only its own bridges, so our networks
# come from a pool no other daemon uses and DOCKER-USER accepts that pool (docs/environment.md).
DOCKER_POOL=10.203.0.0/16
DOCKER_BIP=10.204.0.1/24  # docker0, outside the pool
# dockerd answers within seconds; after this long it will not. The step then fails with Docker's own words.
DOCKER_WAIT_SECONDS=180

install_docker() {
  dpkg -s docker-ce >/dev/null 2>&1 && return
  apt-get update
  apt-get install -y ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
}

DOCKER_CONF_CHANGED=0
replace_if_changed() {
  # replace_if_changed <new> <target> <mode>: root-owned with <mode> on every run; the content
  # is replaced (and docker restarted later) only when it differs.
  if [ -L "$2" ]; then
    echo "$2 is a symbolic link. Remove it and run the setup again." >&2
    exit 1
  fi
  if cmp -s "$1" "$2"; then
    chown root:root "$2"
    chmod "$3" "$2"
    return
  fi
  install -D -o root -g root -m "$3" "$1" "$2"
  DOCKER_CONF_CHANGED=1
}

configure_docker() {
  # daemon.json: our address pool, and the default bridge (docker0) on an address range of ours.
  # The default bridge must exist: the Supabase CLI maps host.docker.internal to host-gateway,
  # which Docker derives from docker0. Other keys stay. docker.service re-adds the DOCKER-USER
  # accept on every start.
  local tmp
  tmp=$(mktemp)
  python3 - "$DOCKER_POOL" "$DOCKER_BIP" > "$tmp" <<'PY'
import json, os, sys
path = "/etc/docker/daemon.json"
conf = json.load(open(path)) if os.path.exists(path) else {}
conf["default-address-pools"] = [{"base": sys.argv[1], "size": 24}]
conf["bip"] = sys.argv[2]
print(json.dumps(conf, indent=2))
PY
  replace_if_changed "$tmp" /etc/docker/daemon.json 0644

  cat > "$tmp" <<EOF
#!/bin/sh
# Written by /opt/clark-db/wsl.sh, run by docker.service (ExecStartPost). Docker keeps
# DOCKER-USER as is; another daemon on this PC drops our bridges from DOCKER-FORWARD.
# Only container-to-container traffic inside the pool; ports published to Windows go through
# docker-proxy. -I, not -A: a trailing RETURN in DOCKER-USER would make an appended rule dead.
iptables -n -L DOCKER-USER >/dev/null 2>&1 || iptables -N DOCKER-USER
iptables -C DOCKER-USER -s $DOCKER_POOL -d $DOCKER_POOL -j ACCEPT 2>/dev/null ||
  iptables -I DOCKER-USER -s $DOCKER_POOL -d $DOCKER_POOL -j ACCEPT
EOF
  replace_if_changed "$tmp" /usr/local/sbin/clark-docker-user 0755

  # "-": a transient iptables failure must not fail docker.service (and hit its start limit);
  # wsl.sh runs the script directly under set -e, so real failures still surface in setup.
  printf '[Service]\nExecStartPost=-/usr/local/sbin/clark-docker-user\n' > "$tmp"
  replace_if_changed "$tmp" /etc/systemd/system/docker.service.d/clark.conf 0644
  rm -f "$tmp"

  [ "$DOCKER_CONF_CHANGED" = 1 ] || return 0
  if [ "$(ps -p 1 -o comm=)" = "systemd" ]; then
    systemctl daemon-reload
    if systemctl is-active --quiet docker; then systemctl restart docker; fi
  elif service docker status >/dev/null 2>&1; then
    service docker restart
  fi
}

one_clock() {
  # WSL's own time service follows Windows (/dev/ptp_hyperv) for every distro of this PC. Ubuntu's sets the same clock
  # from the internet: each undoes the other, so it ran 3 % fast and stepped back a second every 32 s.
  [ -e /dev/ptp_hyperv ] || return 0
  [ "$(ps -p 1 -o comm=)" = "systemd" ] || return 0
  systemctl disable --now systemd-timesyncd || true  # not installed: nothing to stop
}

start_docker() {
  if [ "$(ps -p 1 -o comm=)" = "systemd" ]; then
    systemctl is-active --quiet docker || systemctl enable --now docker
  else
    service docker status >/dev/null 2>&1 || service docker start
  fi
  docker info >/dev/null 2>&1 && return
  echo "Waiting for the Docker daemon to answer..." >&2
  local end=$((SECONDS + DOCKER_WAIT_SECONDS))
  until docker info >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$end" ]; then
      echo "Docker did not start within $((DOCKER_WAIT_SECONDS / 60)) minutes: $(docker info 2>&1 | tail -n 1)" >&2
      exit 1
    fi
    sleep 1
  done
}

check_stack_network() {
  # `supabase start` can succeed while the containers cannot reach each other (the other
  # daemon's rules); realtime and rest then time out on the database. Fail setup instead.
  if ! timeout 20 docker exec supabase_realtime_clark \
      bash -c 'exec 3<>/dev/tcp/supabase_db_clark/5432' 2>/dev/null; then
    echo "The Supabase containers cannot reach each other (TCP from realtime to db failed)." >&2
    echo "Another Docker daemon on this PC may have changed the firewall rules. Follow the recovery steps in docs/environment.md." >&2
    exit 1
  fi
}

install_supabase_cli() {
  [ -x /usr/local/bin/supabase ] && return  # installed once, never upgraded here
  local arch sha file tmp
  arch=$(dpkg --print-architecture)  # amd64 or arm64, as in the release file names
  case "$arch" in
    amd64) sha=$SUPABASE_CLI_SHA256_AMD64 ;;
    arm64) sha=$SUPABASE_CLI_SHA256_ARM64 ;;
    *) echo "unsupported architecture: $arch" >&2; exit 1 ;;
  esac
  file="supabase_${SUPABASE_CLI_VERSION}_linux_${arch}.tar.gz"
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/$file" \
    "https://github.com/supabase/cli/releases/download/v${SUPABASE_CLI_VERSION}/${file}"
  echo "${sha}  $tmp/$file" | sha256sum -c --quiet -
  tar -xzf "$tmp/$file" -C "$tmp" supabase
  install -m 0755 "$tmp/supabase" /usr/local/bin/supabase
  rm -rf "$tmp"
}

stop_windows_path() {
  # Later sessions of this distro (after its next start) do not import the Windows PATH either.
  # Edits only the one key; [boot] systemd=true and the rest of wsl.conf stay as they are.
  local conf=/etc/wsl.conf
  touch "$conf"
  if grep -q '^appendWindowsPath' "$conf"; then
    sed -i 's/^appendWindowsPath.*/appendWindowsPath=false/' "$conf"
  elif grep -q '^\[interop\]' "$conf"; then
    sed -i '/^\[interop\]/a appendWindowsPath=false' "$conf"
  else
    printf '\n[interop]\nappendWindowsPath=false\n' >> "$conf"
  fi
}

start_stack() {
  one_clock
  start_docker
  /usr/local/sbin/clark-docker-user  # systemd also runs it on every docker start
  cd "$PROJECT_DIR"
  # A running stack ignores config.toml changes: restart it. Plain `stop` keeps the data
  # volumes (only --no-backup deletes them, never used here).
  if [ -n "$(docker ps -q --filter name=supabase_db_)" ]; then
    supabase stop >/dev/null
  fi
  # On success start prints URLs and keys on stdout; let only stderr (progress, errors) through.
  supabase start >/dev/null
  check_stack_network
}

case "${1:-}" in
  provision)
    stop_windows_path
    install_docker
    configure_docker
    start_docker
    /usr/local/sbin/clark-docker-user
    install_supabase_cli
    ;;
  start)
    start_stack
    ;;
  "")
    echo "usage: wsl.sh provision | start | <supabase arguments>" >&2
    exit 2
    ;;
  *)
    cd "$PROJECT_DIR"
    exec supabase "$@"
    ;;
esac

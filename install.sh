#!/usr/bin/env bash
# KTVibes installer for Linux and macOS:
#   curl -LsSf https://raw.githubusercontent.com/andyleenz/KTVibes/main/install.sh | bash
# Installs uv if needed, clones (or updates) KTVibes into ~/KTVibes, installs its Python
# dependencies, and adds a `ktvibes` command to ~/.local/bin.
set -euo pipefail
DIR="${KTVIBES_DIR:-$HOME/KTVibes}"
missing=()
for tool in git ffmpeg node; do command -v "$tool" >/dev/null || missing+=("$tool"); done
if command -v node >/dev/null && (( $(node -p 'process.versions.node.split(".")[0]') < 22 )); then
  echo "Node.js $(node --version) is too old; KTVibes needs 22+ (https://nodejs.org or nvm)."; exit 1
fi
if ((${#missing[@]})); then
  echo "Missing: ${missing[*]}"
  if [[ "$(uname)" == Darwin ]]; then echo "Install with: brew install ${missing[*]}"
  else echo "Install with your package manager, e.g. sudo apt install ${missing[*]/node/nodejs}  (Node.js 22+ needed: distro packages are often older; use https://nodejs.org or nvm)"; fi
  exit 1
fi
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="${UV_INSTALL_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}:$HOME/.local/bin:$PATH"
fi
if [[ -d "$DIR/.git" ]]; then git -C "$DIR" pull --ff-only; else git clone https://github.com/andyleenz/KTVibes.git "$DIR"; fi
# PyTorch with CUDA is several GB; only an NVIDIA GPU uses it. KTVIBES_TORCH=cpu or cu128 overrides; auto detects.
torch="$(printf '%s' "${KTVIBES_TORCH:-auto}" | tr '[:upper:]' '[:lower:]')"
case $torch in cpu | cu128 | auto) ;; *) echo "KTVIBES_TORCH must be cpu, cu128 or auto, not $KTVIBES_TORCH."; exit 1;; esac
if [[ $torch == auto ]]; then
  if [[ "$(uname)" == Darwin ]] || command -v nvidia-smi >/dev/null || [[ -e /proc/driver/nvidia/version ]]; then torch=cu128; else torch=cpu; fi
fi
groups="--no-dev"
if [[ $torch == cpu ]]; then groups="--no-dev --no-group cu128 --group cpu"; echo "Installing the CPU build of PyTorch, without the CUDA libraries."; fi
(cd "$DIR" && uv sync $groups)
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/ktvibes" <<LAUNCHER
#!/usr/bin/env bash
cd "$DIR" && exec uv run $groups ktvibes "\$@"
LAUNCHER
chmod +x "$HOME/.local/bin/ktvibes"
echo
echo "Installed. Run: ktvibes   then open the TV address it prints (usually http://localhost:8765) on the TV computer."
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "(Add ~/.local/bin to your PATH, or run $HOME/.local/bin/ktvibes)";; esac

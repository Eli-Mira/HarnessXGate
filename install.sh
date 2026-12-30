#!/usr/bin/env bash
set -euo pipefail

echo "=== HarnessXGate One-Command Installer (macOS / Linux / WSL) ==="

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] Python 3.10+ is required." >&2
  exit 1
fi

REPO_URL="https://github.com/Eli-Mira/HarnessXGate"
REF="${HARNESSXGATE_REF:-v2.0.0}"
EXPECTED_SHA="${HARNESSXGATE_ARCHIVE_SHA256:-}"
EXPECTED_SHA="$(printf '%s' "$EXPECTED_SHA" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"

if [[ ! "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || [[ "$REF" == -* ]] || [[ "$REF" == *..* ]]; then
  echo "[ERROR] Invalid HARNESSXGATE_REF: $REF" >&2
  exit 1
fi

if [ -n "$EXPECTED_SHA" ] && [[ ! "$EXPECTED_SHA" =~ ^[0-9a-f]{64}$ ]]; then
  echo "[ERROR] HARNESSXGATE_ARCHIVE_SHA256 must be a 64-character hex SHA-256 digest." >&2
  exit 1
fi

INSTALL_DIR="$HOME/.harnessxgate/app"
BIN_DIR="$HOME/.local/bin"
mkdir -p "$BIN_DIR" "$(dirname "$INSTALL_DIR")"

if [ -z "$EXPECTED_SHA" ] && command -v git >/dev/null 2>&1; then
  echo "Installing HarnessXGate @ ${REF}..."
  if [ -d "$INSTALL_DIR/.git" ]; then
    git -C "$INSTALL_DIR" fetch --depth 1 origin "$REF"
    git -C "$INSTALL_DIR" checkout --detach FETCH_HEAD
  else
    rm -rf "$INSTALL_DIR"
    mkdir -p "$INSTALL_DIR"
    git -C "$INSTALL_DIR" init -q
    git -C "$INSTALL_DIR" remote add origin "${REPO_URL}.git"
    git -C "$INSTALL_DIR" fetch --depth 1 origin "$REF"
    git -C "$INSTALL_DIR" checkout --detach FETCH_HEAD
  fi
else
  echo "Downloading HarnessXGate archive @ ${REF}..."
  TMP_TAR="$(mktemp)"
  trap 'rm -f "$TMP_TAR"' EXIT
  curl -fsSL "${REPO_URL}/archive/${REF}.tar.gz" -o "$TMP_TAR"

  if [ -n "$EXPECTED_SHA" ]; then
    if command -v sha256sum >/dev/null 2>&1; then
      ACTUAL_SHA="$(sha256sum "$TMP_TAR" | awk '{print tolower($1)}')"
    elif command -v shasum >/dev/null 2>&1; then
      ACTUAL_SHA="$(shasum -a 256 "$TMP_TAR" | awk '{print tolower($1)}')"
    else
      echo "[ERROR] sha256sum or shasum is required to verify HARNESSXGATE_ARCHIVE_SHA256." >&2
      exit 1
    fi
    if [ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]; then
      echo "[ERROR] Archive SHA-256 mismatch!" >&2
      echo "  Expected: $EXPECTED_SHA" >&2
      echo "  Actual:   $ACTUAL_SHA" >&2
      exit 1
    fi
    echo "[OK] Archive SHA-256 verified."
  fi

  rm -rf "$INSTALL_DIR"
  mkdir -p "$INSTALL_DIR"
  tar -xzf "$TMP_TAR" --strip-components=1 -C "$INSTALL_DIR"
fi

cat > "$BIN_DIR/hxg" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$INSTALL_DIR:\${PYTHONPATH:-}"
exec python3 -m harnessxgate "\$@"
EOF
chmod +x "$BIN_DIR/hxg"
ln -sf "$BIN_DIR/hxg" "$BIN_DIR/harnessxgate"

echo ""
echo "[OK] HarnessXGate (${REF}) installed at $BIN_DIR/hxg"
echo "Make sure $BIN_DIR is on your PATH, then run: hxg"
echo ""
"$BIN_DIR/hxg" ui

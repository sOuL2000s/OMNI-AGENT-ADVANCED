#!/data/data/com.termux/files/usr/bin/bash
# Run Omni Agent on Android inside Termux (F-Droid build of Termux).
#   curl -fsSL https://raw.githubusercontent.com/<you>/<repo>/main/packaging/install-termux.sh | bash
set -e
pkg update -y && pkg install -y python git
DIR="${OMNI_DIR:-$HOME/omni-agent}"
if [ ! -d "$DIR" ]; then
  if [ -n "$OMNI_REPO" ]; then git clone "$OMNI_REPO" "$DIR"
  else echo "Set OMNI_REPO to your repo URL, or unzip the release into $DIR first."; exit 1; fi
fi
cd "$DIR"
python -m venv .venv 2>/dev/null || true
. .venv/bin/activate
pip install -r requirements.txt || pip install python-docx openpyxl python-pptx
[ -f .env ] || cp .env.example .env
cat > "$PREFIX/bin/omni" <<EOS
#!/data/data/com.termux/files/usr/bin/bash
cd "$DIR" && . .venv/bin/activate && exec python -m agent "\$@"
EOS
cat > "$PREFIX/bin/omni-ui" <<EOS
#!/data/data/com.termux/files/usr/bin/bash
cd "$DIR" && . .venv/bin/activate && exec python -m agent ui --port 8780 --no-browser "\$@"
EOS
chmod +x "$PREFIX/bin/omni" "$PREFIX/bin/omni-ui"
echo
echo "Installed. Start the web UI with:  omni-ui"
echo "Then open the printed link in your browser, or in the Omni Android app (set server to http://127.0.0.1:8780)."

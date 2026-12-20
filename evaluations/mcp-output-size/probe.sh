#!/bin/bash
# Ask Claude Code whether a tool result of TOTAL characters reached the model.
#   probe.sh TOTAL PORT        (needs `claude` signed in and `dethrottled` installed)
# Prints OK when the model saw the last row, TOOBIG when the client set the result
# aside (Claude Code writes results over its limit to a file instead).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
TOTAL=$1; PORT=$2
python3 "$HERE/backend.py" "$PORT" "$TOTAL" & BACKEND=$!
trap 'kill $BACKEND' EXIT
sleep 1
CONFIG=$(mktemp)
cat > "$CONFIG" <<J
{"mcpServers": {"dethrottled": {"type": "stdio", "command": "dethrottled",
  "args": ["mcp", "--url", "http://127.0.0.1:$PORT"]}}}
J
for tool in ${TOOLS:-research fetch}; do
  if [ "$tool" = research ]; then
    PROMPT="Call the research tool once with question 'vector database licences' and reply only with the word OK if you could see source contents containing MARKER9, otherwise reply TOOBIG."
  else
    PROMPT="Call the fetch tool once with urls https://example.org/0 through https://example.org/9 (ten urls) and max_chars 100000, then reply only OK if you could see MARKER9 in the result, otherwise reply TOOBIG."
  fi
  ANSWER=$(timeout 300 claude -p "$PROMPT" --output-format json --no-session-persistence \
      --model claude-haiku-5-5 --strict-mcp-config --mcp-config "$CONFIG" --tools "" \
      --allowedTools mcp__dethrottled < /dev/null |
    python3 -c "import json, sys; print(json.load(sys.stdin).get('result', '')[:60])")
  echo "total=$TOTAL tool=$tool -> $ANSWER"
done
rm -f "$CONFIG"

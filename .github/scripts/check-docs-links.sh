#!/usr/bin/env bash
# Checks every docs.stackone.com link in README.md and the plugins against the live site.
# A link passes when the page answers 200 without redirecting and llms.txt lists it,
# so a moved page fails here instead of sending an agent to a stale URL.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

docs_origin="https://docs.stackone.com"
index_url="$docs_origin/llms.txt"
index_file="$(mktemp)"
links_file="$(mktemp)"
trap 'rm -f "$index_file" "$links_file"' EXIT

curl_opts=(--silent --max-time 30 --retry 3 --retry-all-errors --retry-delay 2)

curl "${curl_opts[@]}" --show-error --fail --location "$index_url" > "$index_file"

# One line per link: file, line and URL, tab separated. A link written without a scheme
# gets https://. A fragment, a query string, a trailing slash or trailing punctuation
# belongs to the sentence or the reader's view, not the page.
tab="$(printf '\t')"
grep -rnoE '(https?://)?docs\.stackone\.com[^][:space:]<>"'"'"'`)*|{}\\]*' README.md .claude-plugin plugins \
    --include='*.md' --include='*.json' --exclude-dir=fixtures --exclude-dir=node_modules \
  | sed -E "s|^([^:]+):([0-9]+):(https?://)?|\1${tab}\2${tab}https://|; s/[#?].*\$//; s/[.,:;]+\$//; s|/\$||" \
  > "$links_file" || true

urls="$(cut -f3 "$links_file" | sort -u)"

checked=0
failures=0
while IFS= read -r url; do
  [ -n "$url" ] || continue

  path="${url#"$docs_origin"}"
  if [ -z "$path" ] || [ "$path" = "/" ]; then
    continue
  fi
  checked=$((checked + 1))

  response="$(curl "${curl_opts[@]}" --output /dev/null \
    --write-out '%{http_code} %{redirect_url}' "$url" || true)"
  status="${response%% *}"
  status="${status:-000}"
  location="${response#* }"

  # llms.txt lists pages as .md; an asset such as llms.txt itself or openapi.json is not a page.
  base="${path##*/}"
  case "$base" in
    *.md) page=true ;;
    *.*) page=false ;;
    *) page=true ;;
  esac

  problem=""
  case "$status" in
    200)
      if [ "$page" = true ] && ! grep -qF "(${url%.md}.md)" "$index_file"; then
        problem="is not listed in llms.txt"
      fi
      ;;
    3*) problem="redirects ($status) to ${location:-an unknown location}" ;;
    *) problem="returned HTTP $status" ;;
  esac

  if [ -n "$problem" ]; then
    failures=$((failures + 1))
    echo "FAIL $url $problem"
    awk -F '\t' -v url="$url" '$3 == url { print "     " $1 ":" $2 }' "$links_file" | sort -u
  fi
done <<< "$urls"

if [ "$checked" -eq 0 ]; then
  echo "No docs.stackone.com links found under README.md and plugins, so the link extraction is broken."
  exit 1
fi

echo "Checked $checked docs.stackone.com links, $failures failing."
[ "$failures" -eq 0 ]

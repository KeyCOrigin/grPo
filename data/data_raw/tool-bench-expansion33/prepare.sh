#!/bin/sh
set -eu
deps=${TOOL_BENCH_EXPANSION_DEPS:-/workspace/scratch/tool-bench-expansion}
mkdir -p "$deps/bin" "$deps/npm"
npm --prefix "$deps/npm" --cache "$deps/npm-cache" install --no-audit --no-fund \
    shopify-mcp@1.0.8 kubernetes-mcp-server@0.1.1 @supabase/mcp-server-supabase@0.15.0
UV_CACHE_DIR="$deps/uv" uv pip install --python "${TOOL_BENCH_PYTHON:-python3.13}" --target "$deps/python" \
    pagerduty-mcp==1.1.0 okta-mcp-server==1.1.7
for command in okta-mcp-server pagerduty-mcp; do
    if [ ! -f "$deps/python/bin/$command.py" ]; then
        mv "$deps/python/bin/$command" "$deps/python/bin/$command.py"
    fi
    cat > "$deps/python/bin/$command" <<WRAPPER
#!/bin/sh
export PYTHONPATH=/opt/python
exec /usr/bin/python3.13 /opt/python/bin/$command.py "\$@"
WRAPPER
    chmod +x "$deps/python/bin/$command"
done
version=1.4.1
archive="terraform-mcp-server_${version}_linux_amd64.zip"
url="https://releases.hashicorp.com/terraform-mcp-server/$version"
curl -fsS "$url/$archive" -o "$deps/$archive"
curl -fsS "$url/terraform-mcp-server_${version}_SHA256SUMS" -o "$deps/terraform_SHA256SUMS"
(cd "$deps" && awk -v file="$archive" '$2 == file' terraform_SHA256SUMS | sha256sum -c -)
unzip -oj "$deps/$archive" terraform-mcp-server -d "$deps/bin"
docker build -t tool-bench-tools:expansion - <<'DOCKER'
FROM tool-bench-tools:local
RUN apt-get update && apt-get install -y --no-install-recommends python3 jq && rm -rf /var/lib/apt/lists/*
DOCKER

#!/bin/sh
# Run the integration tests in a podman container with no network access.
#
# The PyRI repositories (pyri.repos in pyri-core) are expected next to this repository, as in a development
# workspace. The mini training simulator is installed in the image from PyPI. Each package is mounted read-only and installed in the container from a
# copy, with no network: the image (podman/Containerfile) has all the third-party dependencies.
#
# Usage: podman/run_tests.sh [--browser] [pytest arguments]
#   --browser  Also run the WebUI tests (tests/browser) in Chromium. This first sets up the WebUI static data
#              directory (Pyodide, the JavaScript packages and the browser wheels) with pyri-webui-install, in a
#              container with network access; the tests then run with no network, as before.
# Environment:
#   PYTHON_VERSION  Python version of the image (default 3.14). The image is built if it does not exist.
#   PYRI_SRC_DIR    Directory with the repositories (default: the parent of this repository)
#   PYRI_TEST_OUT   Directory for the logs (default: a new directory under /tmp)
#   PYRI_WEBUI_STATIC  WebUI static data directory for --browser (default /tmp/pyri-integration-tests-webui-static;
#                   kept between runs, so the downloads are reused)
#   PYRI_DOWNLOAD_CACHE  Download cache for --browser (default /tmp/pyri-integration-tests-cache): pip's cache and
#                   the third-party browser wheels. The WebUI setup first resolves the wheels from this cache with no
#                   network, and uses the package indexes only when something is missing.
#   REFRESH_DOWNLOADS  Set to 1 to resolve the browser wheels with the package indexes (for newer versions)
#   REBUILD_IMAGE   Set to 1 to rebuild the image (it is also rebuilt when the Containerfile changes)
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
src="${PYRI_SRC_DIR:-$(dirname "$repo")}"
py="${PYTHON_VERSION:-3.14}"

browser=0
if [ "${1:-}" = "--browser" ]; then
    browser=1
    shift
fi

PACKAGES="pyri-common pyri-variable-storage pyri-device-manager pyri-devices-states pyri-sandbox pyri-program-master
pyri-robotics pyri-vision pyri-core pyri-cli pyri-integration-tests robotraconteur_json_python"
# The MCP server (a repository of its own) is tested when it is in the workspace
if [ -f "$src/pyri-mcp/pyproject.toml" ]; then
    PACKAGES="$PACKAGES pyri-mcp"
fi
# The example plugin (a package's user module, entry point pyri.user_modules) is tested when it is in the workspace
if [ -f "$src/pyri-example-plugin/pyproject.toml" ]; then
    PACKAGES="$PACKAGES pyri-example-plugin"
fi
BROWSER_PACKAGES="pyri-common pyri-webui-browser pyri-robotics-browser pyri-vision-browser"
# The packages whose webui_resources.json declare the browser packages and the JavaScript packages
DECLARING_PACKAGES="pyri-webui-resources pyri-webui-server pyri-robotics pyri-vision"

if [ $browser = 1 ]; then
    image="localhost/pyri-integration-tests:py$py-browser"
    target=browser
    PACKAGES="$PACKAGES pyri-webui-resources pyri-webui-server"
else
    image="localhost/pyri-integration-tests:py$py"
    target=base
fi

out="${PYRI_TEST_OUT:-$(mktemp -d /tmp/pyri-integration-tests.XXXXXX)}"
mkdir -p "$out"

# The image is labeled with the hash of the Containerfile it was built from, so a changed Containerfile rebuilds it
containerfile_hash="$(sha256sum "$here/Containerfile" | cut -d' ' -f1)"
if [ "${REBUILD_IMAGE:-0}" = 1 ] || ! podman image exists "$image" \
    || [ "$(podman image inspect --format '{{index .Labels "containerfile-hash"}}' "$image")" != "$containerfile_hash" ]; then
    podman build --build-arg "PYTHON_VERSION=$py" --target "$target" --label "containerfile-hash=$containerfile_hash" \
        -t "$image" -f "$here/Containerfile" "$here"
fi

# The folder of a package: in one of the multi-package repositories (pyri-core, pyri-robotics, pyri-vision), or a
# repository of its own (pyri-integration-tests)
package_dir() {
    for d in "$src/pyri-core/$1" "$src/pyri-robotics/$1" "$src/pyri-vision/$1" "$src/$1"; do
        if [ -f "$d/pyproject.toml" ]; then
            echo "$d"
            return
        fi
    done
    echo "Package $1 not found in $src (expected the repositories of pyri.repos in pyri-core)" >&2
    exit 1
}

mounts() {
    for p in "$@"; do
        d="$(package_dir "$p")"
        printf ' -v %s:/src/%s:ro,Z' "$d" "$p"
    done
}

# Copy the mounted repositories to /work, without build outputs and git data
COPY_SOURCES='mkdir -p /work
for p in $PACKAGES; do
    cp -r "/src/$p" "/work/$p"
    rm -rf "/work/$p/build" "/work/$p/.git"
done
cd /work'

extra_run_args=""
if [ $browser = 1 ]; then
    static="${PYRI_WEBUI_STATIC:-/tmp/pyri-integration-tests-webui-static}"
    cache="${PYRI_DOWNLOAD_CACHE:-/tmp/pyri-integration-tests-cache}"
    mkdir -p "$static" "$cache/pip" "$cache/wheels"
    echo "Setting up the WebUI static data directory $static"
    # shellcheck disable=SC2046
    # The server packages declare what the browser needs (webui_resources.json), so they are installed (without
    # their dependencies: only the declarations are read). The local browser packages replace the declared ones.
    # shellcheck disable=SC2086
    podman run --rm $(mounts $BROWSER_PACKAGES $DECLARING_PACKAGES) -v "$static:/static:Z" -v "$cache:/cache:Z" \
        -e PIP_CACHE_DIR=/cache/pip -e REFRESH_DOWNLOADS="${REFRESH_DOWNLOADS:-0}" \
        -e PACKAGES="$BROWSER_PACKAGES $DECLARING_PACKAGES" -e DECLARING_PACKAGES="$DECLARING_PACKAGES" "$image" \
        sh -euc "$COPY_SOURCES"'
        pip install --quiet --root-user-action=ignore --disable-pip-version-check --no-deps --no-build-isolation \
            $(for p in $DECLARING_PACKAGES; do echo "./$p"; done)
        webui_install() {
            pyri-webui-install --static-data-dir /static "$@" ./pyri-common ./pyri-webui-browser \
                ./pyri-robotics-browser ./pyri-vision-browser -- --no-build-isolation --disable-pip-version-check \
                --quiet --find-links /cache/wheels
        }
        # First from the download cache, with no network; the package indexes only when something is missing
        if [ "$REFRESH_DOWNLOADS" != 1 ] && webui_install --offline > /tmp/offline.txt 2>&1; then
            echo "WebUI setup: everything came from the download cache"
        else
            [ "$REFRESH_DOWNLOADS" = 1 ] || echo "WebUI setup: not everything is in the download cache; using the package indexes"
            webui_install
        fi
        # Keep the third-party wheels for the next run (the PyRI packages are built from the source tree each time)
        for w in /static/wheels/*.whl; do
            case "${w##*/}" in pyri_*) ;; *) [ -e "/cache/wheels/${w##*/}" ] || cp "$w" /cache/wheels/ ;; esac
        done
    '
    extra_run_args="-v $static:/static:ro,Z -e PYRI_WEBUI_STATIC_DATA_DIR=/static"
fi

# shellcheck disable=SC2046,SC2086
podman run --rm --network none --shm-size=1g $(mounts $PACKAGES) -v "$out:/out:Z" $extra_run_args \
    -e PACKAGES="$PACKAGES" -e PYRI_TEST_LOG_DIR=/out/logs "$image" sh -euc "$COPY_SOURCES"'
        pip install --quiet --root-user-action=ignore --disable-pip-version-check --no-index --no-deps \
            --no-build-isolation $(for p in $PACKAGES; do echo "./$p"; done)
        cd /work/pyri-integration-tests
        exec python -m pytest -v -p no:cacheprovider --junitxml=/out/junit.xml "$@"
    ' sh "$@" && status=0 || status=$?

echo "Logs and results: $out"
exit $status

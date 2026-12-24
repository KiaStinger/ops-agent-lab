# Disposable single-container fixture. The marker survives a container restart.
set -eu
if [ ! -f /state/started ]; then
    touch /state/started
    while [ ! -f /state/fail ]; do sleep 1; done
    exit 42
fi
echo recovered >/state/health
exec httpd -f -p 8080 -h /state

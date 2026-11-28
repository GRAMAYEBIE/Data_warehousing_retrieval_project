#!/usr/bin/env bash
# Deploy production from main: the committed and pushed tree, never the working copy.
#   bash scripts/deploy.sh [host] [services...]      (make deploy HOST=labmac SERVICES="api web")
# Checks: on main, nothing uncommitted, HEAD pushed, CI green for HEAD (SKIP_CI_CHECK=1 to
# bypass, e.g. no network). Then: copy the tree, rebuild and restart the services, and run the
# assistant's evaluation pack when the API changed (the deployment fails if a case fails).
set -euo pipefail

HOST=${1:-labmac}
shift || true
SERVICES=${*:-api web}
DIR=${DEPLOY_DIR:-'~/projects/Data_warehousing_retrieval_project'}
PROFILES="--profile core --profile ai --profile bi --profile orchestration --profile ml \
--profile stream --profile observability"
REMOTE_PATH='export PATH=/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH'

die() { echo "deploy refused: $*" >&2; exit 1; }

[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "production is deployed from main only"
git diff --quiet && git diff --cached --quiet || die "uncommitted changes"
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || die "push main first"

SHA=$(git rev-parse HEAD)
if [ "${SKIP_CI_CHECK:-0}" != 1 ]; then
  REPO=$(git remote get-url origin | sed -E 's#.*github.com[:/](.*)\.git$#\1#; s#.*github.com[:/](.*)$#\1#')
  CONCLUSION=$(curl -s --max-time 30 \
    "https://api.github.com/repos/$REPO/actions/runs?head_sha=$SHA&per_page=1" |
    python -c "import json,sys; r=json.load(sys.stdin).get('workflow_runs', []); print(r[0]['conclusion'] if r else 'none')")
  [ "$CONCLUSION" = success ] || die "CI for ${SHA:0:7} is '$CONCLUSION', not success"
fi

echo "deploying ${SHA:0:7} to $HOST: $SERVICES"
git archive --format=tar HEAD | ssh -o BatchMode=yes "$HOST" "cd $DIR && tar -xf -"
ssh -o BatchMode=yes "$HOST" "$REMOTE_PATH && cd $DIR && \
  docker compose $PROFILES build $SERVICES && \
  docker compose $PROFILES up -d --no-deps --wait $SERVICES"

case " $SERVICES " in
  *" api "*)
    echo "evaluation pack (the deployment fails if a case fails)"
    ssh -o BatchMode=yes "$HOST" "$REMOTE_PATH && cd $DIR && \
      TOKEN=\$(grep '^API_TOKEN=' .env | cut -d= -f2-) && \
      docker compose --profile core --profile tools run --rm --no-deps -T -v \"\$PWD:/repo\" \
        -w /repo --entrypoint python ingestion evals/run_evals.py --api http://api:8000 \
        --token \"\$TOKEN\" --skip-model-down --skip-report"
    ;;
esac
echo "deployed ${SHA:0:7}"

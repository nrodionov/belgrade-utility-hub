#!/bin/bash
set -euo pipefail
if [ ! -f .env ]; then
  echo "Error: .env file missing."
  exit 1
fi
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
echo "Deployment finished."

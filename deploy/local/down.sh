#!/usr/bin/env bash
# Delete the local kind cluster (all pods, data and secrets in it).
set -euo pipefail
kind delete cluster --name eks-platform

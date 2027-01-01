#!/bin/bash
set -euo pipefail

script_dir=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
readonly minimum_kubernetes_major=1
readonly minimum_kubernetes_minor=32

kubelet_version_meets_minimum() {
  local reported_kubelet_version=$1
  local minimum_major=$2
  local minimum_minor=$3
  local kubelet_version_pattern='^v([0-9]+)\.([0-9]+)\.'

  [[ $reported_kubelet_version =~ $kubelet_version_pattern ]] || return 1

  local kubelet_major=${BASH_REMATCH[1]}
  local kubelet_minor=${BASH_REMATCH[2]}

  ! (( kubelet_major < minimum_major ||
       (kubelet_major == minimum_major && kubelet_minor < minimum_minor) ))
}

wait_for_service() {
  local name=$1
  shift
  local deadline=$((SECONDS + 120))

  until "$@"; do
    if (( SECONDS >= deadline )); then
      printf '%s did not become ready within 120 seconds.\n' "$name" >&2
      return 1
    fi
    sleep 2
  done
}

printf '\nStarting the polar Minikube cluster...\n'
minikube start --cpus 2 --memory 4g --driver docker --profile polar

reported_kubelet_version=$(kubectl --context polar get node polar \
  -o 'jsonpath={.status.nodeInfo.kubeletVersion}')
if ! kubelet_version_meets_minimum "$reported_kubelet_version" \
  "$minimum_kubernetes_major" "$minimum_kubernetes_minor"; then
  printf 'Kubernetes v%s.%s or newer is required. The polar node reports %s.\n' \
    "$minimum_kubernetes_major" "$minimum_kubernetes_minor" \
    "${reported_kubelet_version:-no version}" >&2
  exit 1
fi

printf '\nInstalling Gateway API CRDs (Standard Channel)...\n'
kubectl --context polar apply --server-side \
  -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.7.1/standard-install.yaml
kubectl --context polar wait --for=condition=Established --timeout=60s \
  crd/gatewayclasses.gateway.networking.k8s.io \
  crd/gateways.gateway.networking.k8s.io \
  crd/httproutes.gateway.networking.k8s.io

printf '\nInstalling NGINX Gateway Fabric...\n'
helm upgrade --install ngf oci://ghcr.io/nginx/charts/nginx-gateway-fabric \
  --version 2.9.2 --kube-context polar --namespace nginx-gateway --create-namespace
kubectl --context polar --namespace nginx-gateway rollout status \
  deployment/ngf-nginx-gateway-fabric --timeout=5m
kubectl --context polar wait --for=condition=Accepted --timeout=2m gatewayclass/nginx

printf '\nDeploying PostgreSQL and Redis...\n'
kubectl --context polar --namespace default apply -f "$script_dir/services"
kubectl --context polar --namespace default rollout status deployment/polar-postgres --timeout=2m
kubectl --context polar --namespace default rollout status deployment/polar-redis --timeout=2m
wait_for_service PostgreSQL kubectl --context polar --namespace default --request-timeout=5s exec \
  deployment/polar-postgres -- pg_isready -h 127.0.0.1 -U user -d polardb_catalog
wait_for_service Redis kubectl --context polar --namespace default --request-timeout=5s exec \
  deployment/polar-redis -- redis-cli -e ping

kubectl --context polar --namespace default get deployment polar-postgres polar-redis
kubectl config use-context polar
printf '\nThe polar platform is ready. The nginx GatewayClass is accepted, and PostgreSQL and Redis are ready in the default namespace.\n'

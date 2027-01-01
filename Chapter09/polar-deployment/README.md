# Polar Deployment

Run the Polar Bookshop development platform on Minikube.\
The application services live in separate Git repositories.

## Prerequisites

- Bash, Docker running locally, `kubectl`, Minikube, and Helm for the platform setup. The `polar` Minikube profile uses the Docker driver with 2 CPUs and 4 GB of memory.
- Git with SSH access to the Polar Bookshop repositories, JDK 25, and Tilt to run the applications. Use `curl` for the Gateway smoke test.

Clone the deployment repository and run the commands in this guide from its root.

```bash
git clone --branch main git@github.com:fResult-PolarBookshop/polar-deployment.git
cd polar-deployment
```

## Start the local platform

```bash
./kubernetes/platform/development/create-cluster.sh
```

The script starts Minikube on the `polar` profile and checks that the node runs Kubernetes v1.32 or newer.\
It installs the Gateway API v1.7.1 Standard CRDs and NGINX Gateway Fabric 2.9.2, then waits for PostgreSQL and Redis to accept connections in the `default` namespace.\
It selects the `polar` Kubernetes context.

Verify that the `nginx` GatewayClass is accepted and both backing-service Deployments show `READY` as `1/1`.

```bash
kubectl --context polar get gatewayclass nginx
kubectl --context polar --namespace default get deployment polar-postgres polar-redis
```

## Start the applications with Tilt

> [!IMPORTANT]
> To run the full application stack with Tilt, clone `config-service`, `catalog-service`, `order-service`, and `edge-service` from the `fResult-PolarBookshop` GitHub organization.\
> Place all four repositories next to `polar-deployment` under the same parent directory.

The [Tilt application guide](kubernetes/applications/development/README.md#check-out-the-application-repositories) has the clone commands, deployment steps, and Gateway smoke test.

## Tear down the local environment

Stop `tilt up` and any port-forward or Minikube tunnel you started with <kbd>Ctrl</kbd>+<kbd>C</kbd> in their respective terminals.

To remove the application workloads and keep the cluster for a later session, run the following command.\
The backing services, Gateway, and HTTPRoute are managed separately and remain in the cluster.

```bash
tilt down --context polar --namespace default -f kubernetes/applications/development/Tiltfile
```

To remove the entire cluster, run the following script after stopping Tilt and any tunnel or port-forward.\
You can go straight to cluster deletion without running `tilt down` first.

> [!WARNING]
> This command deletes the `polar` cluster, including its workloads, in-cluster data, and copies of the Tilt images.

```bash
./kubernetes/platform/development/destroy-cluster.sh
```

To reclaim disk space from the host Docker copies, review the Tilt images with `docker image ls` and remove the intended tags with `docker image rm`.

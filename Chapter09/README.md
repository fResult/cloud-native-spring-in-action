# Chapter 9 – API Gateway and Circuit Breakers

This chapter expands the Polar Bookshop system with an **Edge Service**: an API gateway that provides a single external entry point while keeping the internal Catalog and Order service APIs decoupled from clients.

Using Spring Cloud Gateway and the reactive Spring stack, you will define routes, route predicates, and filters for forwarding requests to the application services.\
The gateway is also a natural place to handle cross-cutting concerns, including resilience, traffic control, and session management.

You will make service calls more fault-tolerant with Spring Cloud Circuit Breaker and Resilience4J, combining circuit breakers with retries, time limiters, and fallback REST APIs.\
The chapter then uses Redis for request rate limiting and distributed web sessions, before introducing Kubernetes Ingress for managing external traffic into the cluster.

Original source code: [Thomas Vitale's Chapter 9 final project](https://github.com/ThomasVitale/cloud-native-spring-in-action/tree/main/Chapter09/09-end).

---

All commands start from **`Chapter09/`**.

Make sure that you are in `Chapter09` directory.

```console
→ pwd
/path/to/cloud-native-spring-in-action/Chapter09
```

## Prerequisites

Complete the host setup first. For the [host exercises](#run-the-application-on-the-host), you can proceed directly to starting the application. Continue with the Minikube setup if you want to use Kubernetes.

On Windows, run the shell commands and Tilt build helpers from WSL.

### 1. Set up the host tools

- **JDK 25** and the included Gradle wrappers. All four services pin Liberica JDK `25.0.5.0+11-librca` in their `.sdkmanrc` files. Any JDK 25 distribution works.
- **Docker Desktop** or **Docker Engine with the Docker Compose plugin**. Start Docker before running the examples or any tests that use Testcontainers.
- **HTTPie** for the API examples as written (`http`). You can also send equivalent requests with `curl`. The circuit-breaker exercises use **ApacheBench** (`ab`).

To use the pinned JDK, install SDKMAN! if you need it, then open a new terminal in `Chapter09/`. [SDKMAN! installation guide](https://sdkman.io/install)

```bash
curl -fsSL https://get.sdkman.io | bash
```

Install the pinned JDK once and select it in your shell.\
Run `sdk use java 25.0.5.0+11-librca` in each new terminal you use to start a service.

```bash
(cd config-service && sdk env install)
sdk use java 25.0.5.0+11-librca
```

On macOS, install HTTPie with `brew install httpie`.\
Check your JDK and Docker setup before continuing.

```bash
java -version
(cd config-service && ./gradlew --version)
docker info --format '{{.ServerVersion}}'
docker compose version
```

Check that Java reports version 25, the Gradle wrapper starts, and Docker returns a server version.\
Use `http --version` and `ab -V` to check the tools for the exercises you plan to run.

### 2. Start the local Kubernetes cluster

On macOS, install the Kubernetes tools with Homebrew.

```bash
brew install kubectl minikube helm tilt
```

On Linux or WSL, use the official installation guides.\
[kubectl](https://kubernetes.io/docs/tasks/tools/) · [Minikube](https://minikube.sigs.k8s.io/docs/start/) · [Helm](https://helm.sh/docs/intro/install/) · [Tilt](https://docs.tilt.dev/install.html)

> [!TIP]
> From `Chapter09/`, run `./polar-deployment/kubernetes/platform/development/create-cluster.sh` to start Minikube, install the Gateway API CRDs and NGINX Gateway Fabric, and deploy PostgreSQL and Redis.\
> The script covers both the manual Kubernetes setup and the [PostgreSQL and Redis setup](#start-postgresql-and-redis-in-minikube).\
> Once the script reports that the platform is ready, use the [platform verification commands](#verify-the-platform-before-starting-tilt) and continue with Tilt.\
> If the host apps are still running, [stop them first](#4-stop-the-host-environment).

Start or resume the `polar` profile with Docker.\
This is the profile the Tilt image helpers load application images into.

```bash
kubectl version --client
minikube version
helm version --short
tilt version

minikube start --cpus 2 --memory 4g --driver docker --profile polar
kubectl config use-context polar
kubectl --context polar get nodes
```

Continue when the `polar` node shows `Ready` and Kubernetes is version 1.32 or newer.\
Headlamp Desktop is optional for inspecting the cluster. \
Kubeconform is only needed for [manifest validation](#validate-k8s-definition).

### 3. Install Gateway API and NGINX Gateway Fabric

Install the Gateway API v1.7.1 Standard CRDs before installing the NGINX Gateway Fabric 2.9.2 controller.\
Both install commands can be rerun on the `polar` cluster.\
[Helm installation guide](https://docs.f5.com/nginx-gateway-fabric/2/install/helm/)

> [!NOTE]
> This chapter uses the Gateway API v1.7.1 patch release.\
> NGINX lists Gateway API v1.7.0 for NGINX Gateway Fabric 2.9.2 and pins it in that release's CRD manifests.\
> [NGINX compatibility table](https://github.com/nginx/nginx-gateway-fabric/blob/main/README.md#technical-specifications) · [NGINX Gateway Fabric 2.9.2 CRD pin](https://raw.githubusercontent.com/nginx/nginx-gateway-fabric/v2.9.2/config/crd/gateway-api/standard/kustomization.yaml)

```bash
kubectl --context polar apply --server-side \
  -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.7.1/standard-install.yaml

kubectl --context polar wait --for=condition=Established --timeout=60s \
  crd/gatewayclasses.gateway.networking.k8s.io \
  crd/gateways.gateway.networking.k8s.io \
  crd/httproutes.gateway.networking.k8s.io
```

```bash
helm upgrade --install ngf oci://ghcr.io/nginx/charts/nginx-gateway-fabric \
  --version 2.9.2 --kube-context polar --namespace nginx-gateway --create-namespace

kubectl --context polar --namespace nginx-gateway rollout status \
  deployment/ngf-nginx-gateway-fabric --timeout=5m
kubectl --context polar wait --for=condition=Accepted --timeout=2m gatewayclass/nginx
kubectl --context polar get gatewayclass nginx
```

The setup is ready when the deployment rolls out and the `nginx` GatewayClass shows `ACCEPTED=True`.\
The Chapter 9 Gateway manifest uses that class.

## Run the application on the host

Run the four Spring Boot services on your machine with `bootRun`. Docker Compose runs PostgreSQL for Catalog and Order, and Redis for Edge's rate limiter and web sessions.

### 1. Start PostgreSQL and Redis

```console
→ docker compose -f polar-deployment/docker/compose.yml up -d polar-postgres polar-redis 
[+] up 2/2
 ✔ Container polar-redis    Started                                                                              0.1s
 ✔ Container polar-postgres Started   
```

Run these checks again if either service is still starting.

PostgreSQL should report `accepting connections`:

```console
→ docker compose -f polar-deployment/docker/compose.yml exec -T polar-postgres pg_isready -h 127.0.0.1 -U user -d polardb_catalog
127.0.0.1:5432 - accepting connections
```

And Redis should return `PONG`:

```console
→ docker compose -f polar-deployment/docker/compose.yml exec -T polar-redis redis-cli ping
PONG
```

### 2. Start the applications

Open a separate terminal in `Chapter09/` for each service and leave each `bootRun` process running.\
Use another terminal for the HTTP checks.\
Start Config Service first.\
It clones its configuration repository from GitHub at startup and needs network access to GitHub.

```bash
(cd config-service && ./gradlew bootRun)
```

Wait for `200 OK` with a Config Server response before starting Catalog, Order, or Edge.\
All three fetch their startup configuration from Config Service.

```bash
http --check-status :8888/catalog-service/default
```

Start Catalog Service. Its `bootRun` task enables the `testdata` profile.\
On each start, `BookDataLoader` deletes the existing catalog and loads `1234567891` (*Northern Lights*) and `1234567892` (*Polar Journey*).\
Check that the first book is available before submitting an order.\
[Catalog build configuration](catalog-service/build.gradle.kts) · [BookDataLoader](catalog-service/src/main/java/com/polarbookshop/catalogservice/demo/BookDataLoader.java)

```bash
(cd catalog-service && ./gradlew bootRun)
```

```bash
http --check-status :9001/books/1234567891
```

Start Order Service and wait for `GET /orders` to return `200 OK`.\
Order uses PostgreSQL at startup and contacts Catalog when you submit an order.

```bash
(cd order-service && ./gradlew bootRun)
```

```bash
http --check-status :9002/orders
```

Start Edge Service.\
Once it is running on port `9000`, use the requests below to verify both gateway routes.

```bash
(cd edge-service && ./gradlew bootRun)
```

### 3. Exercise the Edge Service API

#### Verify the Catalog and Order routes

```bash
http --check-status :9000/books
http --check-status POST :9000/orders isbn=1234567891 quantity:=1
```

`GET /books` should return `200 OK` with both preloaded books.\
`POST /orders` should return `201 Created` with `status` set to `ACCEPTED`.\
Order also returns `201 Created` when it saves a `REJECTED` order, so check the response body for the order status.

<details>
<summary>Equivalent <code>curl</code> commands for the gateway requests</summary>

```bash
curl --fail-with-body -i http://localhost:9000/books
curl --fail-with-body -i http://localhost:9000/orders \
  -H 'Content-Type: application/json' \
  --data '{"isbn":"1234567891","quantity":1}'
```

</details>

#### Fault Tolerance Situation

Let's stop **Catalog**, **Order**, and **Edge** services with <kbd>Ctrl</kbd>+<kbd>C</kbd> in their terminals.\
Keep Config Service, PostgreSQL, and Redis running.\
Restart Edge to clear the circuit breaker history from the previous requests.\
Raise the Redis rate limiter's burst capacity for the benchmark so all 21 requests can reach the circuit breaker.

```bash
(cd edge-service && RATE_LIMITER_BURST_CAPACITY=100 ./gradlew bootRun)
```

Wait for Edge to finish starting before running ApacheBench.

```console
→ ab -n 21 -c 1 -m POST http://localhost:9000/orders
.
.
.
Complete requests:      21
...
Non-2xx responses:      21
```

**Notice that the console of Edge Service process:**

As the circuit breaker is configured to trip to the open state when at least 50% of the calls in a 20-sized time window fails.\
Since we have just started the application, the circuit will transition to open state after 20 requests.\
In the application logs, we can analyze how the requests have been handled.\
The first 20 requests try to contact Order Service and register an `ERROR` event when the connection fails.

```console
Event ERROR published: 2026-11-21T01:06:01.676425+07:00[Asia/Bangkok]: CircuitBreaker 'orderCircuitBreaker' recorded an error
```

At the 20th request, a `FAILURE_RATE_EXCEEDED` event is recorded because it exceeded the failure threshold.\
That will result in a `STATE_TRANSITION` event that will open the circuit.

```console
Event ERROR published: 2026-11-21T01:06:01.678957+07:00[Asia/Bangkok]: CircuitBreaker 'orderCircuitBreaker' recorded an error: 'io.netty.channel.AbstractChannel$AnnotatedConnectException: Connection refused (connect failed): localhost/[0:0:0:0:0:0:0:1]:9002'. Elapsed time: xxx ms
Event FAILURE_RATE_EXCEEDED published: 2026-11-21T01:06:01.679157+07:00[Asia/Bangkok]: CircuitBreaker 'orderCircuitBreaker' exceeded failure rate threshold.
Event STATE_TRANSITION published: 2026-11-21T01:06:01.680079+07:00[Asia/Bangkok]: CircuitBreaker 'orderCircuitBreaker' changed state from CLOSED to OPEN
```

Then, the 21st request will not even try contacting Order Service: the circuit is open, so it cannot go through.\
A `NOT_PERMITTED` event is registered to signal why the request failed.

```console
Event NOT_PERMITTED published: 2026-11-21T01:06:01.681718+07:00[Asia/Bangkok]: CircuitBreaker 'orderCircuitBreaker' recorded a call which was not permitted.
```

Now, let's see what happens when we call a `GET` endpoint for which both retries and fallback have been configured.\
Stop Edge with <kbd>Ctrl</kbd>+<kbd>C</kbd> and restart it to clear its circuit breaker state.\
Wait for it to finish starting before sending requests.

```bash
(cd edge-service && RATE_LIMITER_BURST_CAPACITY=100 ./gradlew bootRun)
```

Run the Catalog benchmark through Edge.

```bash
ab -n 21 -c 1 http://localhost:9000/books
```

Check the Edge logs for the `catalogCircuitBreaker` state transition.\
Catalog's read fallback returns `200 OK`, so the benchmark can report successful HTTP responses while the circuit is open.\
Send the requests below to inspect the fallback responses.

```bash
http :9000/books
http POST :9000/books
```

The `GET` returns an empty JSON list (`[]`) and an `X-Fallback-Reason` response header.\
The `POST` returns `503 Service Unavailable` with an `application/problem+json` response.\
When the circuit is open, the reason is `CIRCUIT_OPEN`.

The Edge gateway's `catalog-route` routes failed calls to `/catalog-fallback`.\
`WebEndpoints.kt` registers the `GET` and `POST` fallback routes.\
[Edge gateway configuration][edge-service-config] · [Fallback routes][edge-service-web-endpoints]

The Edge gateway's `order-route` uses `orderCircuitBreaker` and has no fallback handler.\
With Order Service stopped, requests to `/orders` through Edge return an HTTP error.\
Use the Edge logs to distinguish a failed connection from a request blocked by the circuit breaker.\
[Edge gateway configuration][edge-service-config]

```bash
http :9000/orders
http POST :9000/orders isbn=1234567891 quantity:=1
```

### 4. Stop the host environment

Stop each `bootRun` process that is still running with <kbd>Ctrl</kbd>+<kbd>C</kbd> in its terminal, then stop the two Compose services.

```bash
docker compose -f polar-deployment/docker/compose.yml stop polar-postgres polar-redis
```

> [!NOTE]
> **`docker compose stop` keeps the containers and their data.**\
> The next `docker compose up -d` reuses them, including any saved orders.\
> Catalog reloads its sample books on startup when `bootRun` activates the `testdata` profile.

## Develop the local cluster with Tilt

This chapter runs all four applications on Minikube using the service directories already included in `Chapter09/`.

> [!TIP]
> To run the same environment from the separate repositories in the `fResult-PolarBookshop` GitHub organization, follow the [Polar Deployment guide](polar-deployment/README.md).

If you ran the host exercises, follow [Stop the host environment](#4-stop-the-host-environment) first.\
Stopping the host `bootRun` processes frees ports `8888` and `9000–9002` for Tilt.

Complete [the Minikube setup](#2-start-the-local-kubernetes-cluster) and [the Gateway API setup](#3-install-gateway-api-and-nginx-gateway-fabric).\
The applications and backing services use the `default` namespace in the `polar` context.

### 1. Prepare and verify the Minikube platform

> [!NOTE]
> If you ran `create-cluster.sh`, go straight to [platform verification](#verify-the-platform-before-starting-tilt).\
> If you set up Minikube manually, [start PostgreSQL and Redis](#start-postgresql-and-redis-in-minikube), then run the same verification checks.

#### Start PostgreSQL and Redis in Minikube

These platform services stay available across `tilt down` and `tilt up` cycles.

```bash
kubectl --context polar --namespace default apply -f polar-deployment/kubernetes/platform/development/services
kubectl --context polar --namespace default rollout status deployment/polar-postgres --timeout=2m
kubectl --context polar --namespace default rollout status deployment/polar-redis --timeout=2m
```

Repeat these checks until PostgreSQL reports `accepting connections` and Redis returns `PONG`.

```bash
kubectl --context polar --namespace default exec deployment/polar-postgres -- pg_isready -h 127.0.0.1 -U user -d polardb_catalog
kubectl --context polar --namespace default exec deployment/polar-redis -- redis-cli -e ping
```

#### Verify the platform before starting Tilt

Confirm that the `nginx` GatewayClass shows `ACCEPTED=True`.

```bash
kubectl --context polar get gatewayclass nginx
```

Use `kubectl get deployment` to check both backing services before starting Tilt.\
In the `READY` column, `1/1` means the deployment has one ready replica out of one expected.

```console
→ kubectl --context polar --namespace default get deployment polar-postgres polar-redis
NAME            READY  UP-TO-DATE  AVAILABLE  AGE
polar-postgres  1/1    1           1          52m
polar-redis     1/1    1           1          52m
```

### 2. Start the applications with Tilt

```bash
tilt up --context polar --namespace default -f polar-deployment/kubernetes/applications/development/Tiltfile
```

The first run can take several minutes.\
Tilt builds the four application images one at a time with Cloud Native Buildpacks and loads them into the `polar` profile.\
Open the [Tilt UI](http://localhost:10350) and wait until all four services are green before moving to step 3.

| Service | Tilt port forward       |
|---------|-------------------------|
| Config  | <http://localhost:8888> |
| Catalog | <http://localhost:9001> |
| Order   | <http://localhost:9002> |
| Edge    | <http://localhost:9000> |

### 3. Configure and test Gateway API routing

Confirm that the `nginx` GatewayClass is accepted in [platform verification](#verify-the-platform-before-starting-tilt).\
Apply `polar-gateway` and `edge-route` in the `default` namespace alongside `edge-service`.\
The Gateway listens on port `80`, and the HTTPRoute sends requests to `edge-service:80`.\
[Gateway manifest](polar-deployment/kubernetes/platform/development/gateway/gateway.yml) · [HTTPRoute manifest](edge-service/k8s/httproute.yml)

```bash
kubectl --context polar --namespace default apply -f polar-deployment/kubernetes/platform/development/gateway/gateway.yml
kubectl --context polar --namespace default apply -f edge-service/k8s/httproute.yml
```

NGINX Gateway Fabric creates the `polar-gateway-nginx` LoadBalancer Service in the Gateway's namespace.\
In the local example below, its external IP is pending before the Minikube tunnel starts.\
[NGINX Gateway Fabric data plane](https://docs.f5.com/nginx-gateway-fabric/2/install/deploy-data-plane/)

```console
→ kubectl --context polar --namespace default get service polar-gateway-nginx
NAME                 TYPE          CLUSTER-IP       EXTERNAL-IP  PORT(S)       AGE
polar-gateway-nginx  LoadBalancer  10.109.222.215   <pending>    80:32581/TCP  3h19m
```

#### Access the Gateway with Minikube tunnel

For an end-to-end check, use the same entry point as your clients.\
In production, send the request to the application's usual HTTPS URL so the check covers DNS, TLS, and load balancing.\
In this Minikube setup, use `minikube tunnel` to reach the Gateway through the LoadBalancer Service's external IP.\
[Google SRE on black-box monitoring](https://sre.google/sre-book/monitoring-distributed-systems/)

Start the tunnel in a separate terminal and keep it running.\
Minikube may ask for `sudo` permission to expose port `80`.\
[Minikube LoadBalancer setup](https://minikube.sigs.k8s.io/docs/handbook/accessing/#loadbalancer-access)

```bash
minikube tunnel --profile polar
```

From another terminal, wait for the Gateway to be programmed and check the route's status.

```bash
kubectl --context polar --namespace default wait --for=condition=Programmed --timeout=2m gateway/polar-gateway
kubectl --context polar --namespace default describe httproute edge-route
```

Under `Status`, check that the HTTPRoute's entry for `polar-gateway` shows both `Accepted=True` and `ResolvedRefs=True`.\
Use `kubectl get gateway` to see the Gateway address and `kubectl get service` to confirm the external IP and HTTP port.\
The tested Minikube setup reported `127.0.0.1` for both.

```console
→ kubectl --context polar --namespace default get gateway polar-gateway
NAME           CLASS  ADDRESS    PROGRAMMED  AGE
polar-gateway  nginx  127.0.0.1  True        3h22m

→ kubectl --context polar --namespace default get service polar-gateway-nginx
NAME                 TYPE          CLUSTER-IP      EXTERNAL-IP  PORT(S)       AGE
polar-gateway-nginx  LoadBalancer  10.109.222.215  127.0.0.1    80:32581/TCP  3h19m
```

#### Test the book and order routes through the Gateway

Send both requests to the Gateway's external IP on port `80`.\
When the IP is `127.0.0.1`, use `localhost` as shown below.\
The response body contains *Northern Lights* (`1234567891`) and *Polar Journey* (`1234567892`) from the running Catalog Service.

```console
→ http localhost/books
HTTP/1.1 200 OK
Content-Type: application/json
Server: nginx
...
```

Create an order for one copy of *Northern Lights* through the same Gateway address.\
The Gateway routes the request to Edge Service, which forwards it to Order Service.\
Check for `201 Created` and `"status": "ACCEPTED"` in the response body.\
A saved `REJECTED` order also returns `201 Created`.

```console
→ http POST localhost/orders isbn=1234567891 quantity:=1
HTTP/1.1 201 Created
Content-Type: application/json
Server: nginx
...
```

> [!TIP]
> **Use port-forwarding to troubleshoot Gateway routing.**\
> Start here if you only need to test the HTTPRoute and local port `80` is busy, or you lack permission to open it.\
> You can also use this check when the tunnel request fails.
>
> `kubectl` forwards `localhost:8080` to one NGINX Pod selected by the Service, bypassing the external load balancer.\
> Keep this command running in a separate terminal.\
> [Kubernetes port-forward reference](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_port-forward/)
>
> ```bash
> kubectl --context polar --namespace default port-forward svc/polar-gateway-nginx 8080:80
> ```
>
> From another terminal, request the same book list.
>
> ```bash
> curl --fail-with-body -i http://localhost:8080/books
> ```
>
> If you get both books on `8080` but the external IP fails, check the tunnel and LoadBalancer address.\
> If `8080` also fails, try `http :9000/books` through Tilt to check Edge directly.

### 4. Stop Tilt and optionally delete the cluster

Stop `tilt up` and any tunnel or port-forward you started with <kbd>Ctrl</kbd>+<kbd>C</kbd> in their respective terminals.

To keep the cluster for another session, run `tilt down`.\
PostgreSQL, Redis, the Gateway, and the HTTPRoute were applied separately and remain in the cluster.\
If you also want to remove the built images, follow [the image cleanup steps](#reclaim-disk-space-used-by-tilt-images) while the profile is still running.\
[Tilt CLI reference](https://docs.tilt.dev/cli/tilt_down.html)

```bash
tilt down --context polar --namespace default -f polar-deployment/kubernetes/applications/development/Tiltfile
```

To shut down the `polar` cluster between sessions and keep its data, run `minikube stop`.\
If you plan to [clean up Minikube images](#clean-up-minikube-images), do that before stopping the cluster.\
[Minikube stop](https://minikube.sigs.k8s.io/docs/commands/stop/)

```bash
minikube stop --profile polar
```

When you return, run `minikube start --profile polar` before starting Tilt again.

To remove the entire local `polar` cluster, run the script or its manual equivalent after stopping Tilt and any tunnel or port-forward.\
You can go straight to cluster deletion without running `tilt down` or `minikube stop` first.\
[Minikube delete](https://minikube.sigs.k8s.io/docs/commands/delete/)

> [!WARNING]
> Both commands delete the `polar` cluster, including its workloads, in-cluster data, and copies of the Tilt images.

```bash
./polar-deployment/kubernetes/platform/development/destroy-cluster.sh
```

```bash
minikube delete --profile polar
```

If you also want to reclaim disk space from the remaining host copies, follow the [Docker image cleanup steps](#reclaim-disk-space-used-by-tilt-images).

#### Reclaim disk space used by Tilt images

Tilt builds application images in your host Docker daemon and loads copies into Minikube.\
Deleting the `polar` cluster removes its copies.\
If you keep the cluster, clean up its images after `tilt down` while the profile is still running.\
Clean up the host Docker images in either case.

> [!CAUTION]
> Review the image lists before running the removal commands.\
> The tags can also match builds from another chapter or checkout.\
> If you share those images, pass only the reviewed image references to `docker image rm` or `minikube image rm --profile polar`.

##### Clean up host Docker images

In the host Docker daemon, list and remove the four services' `tilt-*` application images and the `*-service-tilt-run:local` base images built for Tilt.

```bash
docker_tilt_images='^(catalog|config|edge|order)-service(:tilt-.+|-tilt-run:local)$'
docker image ls --format '{{.Repository}}:{{.Tag}}' | grep -E "$docker_tilt_images"
```

```bash
docker image ls --format '{{.Repository}}:{{.Tag}}' | grep -E "$docker_tilt_images" | xargs -r docker image rm
```

##### Clean up Minikube images

If you kept `polar`, list and remove the application images from its image store.\
Run these commands before stopping the profile.

```bash
minikube_tilt_images='^(docker\.io/library/)?(catalog|config|edge|order)-service:tilt-.+$'
minikube image ls --profile polar | grep -E "$minikube_tilt_images"
```

```bash
minikube image ls --profile polar | grep -E "$minikube_tilt_images" | xargs -r -n 1 minikube image rm --profile polar
```

## Validate K8s Definition

> [!IMPORTANT]
> Since the *Gateway* and *HTTPRoute* APIs are the CRDs (Custom Resource Definitions), we have to assign the `-schema-location` both `default`, and the specific URL.

```bash
kubeconform --strict --summary --verbose \
  -schema-location default \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  config-service/k8s \
  catalog-service/k8s \
  edge-service/k8s \
  order-service/k8s \
  polar-deployment/kubernetes/platform
```

At the last line of the result should be something like this.

```console
Summary: 12 resources found in 10 files - Valid: 12, Invalid: 0, Errors: 0, Skipped: 0
```

[edge-service-config]: edge-service/src/main/resources/application.yaml
[edge-service-web-endpoints]: edge-service/src/main/kotlin/com/polarbookshop/edgeservice/web/WebEndpoints.kt

---

<footer>
  <div align=center>
    <br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>.<br><br>
  </div>

  <p align=center>
    [This Space Intentionally Left Blank]
  </p>

  <p align=center>
    The bottom of every page is padded so readers can maintain a consistent eyeline.
  </p>
</footer>

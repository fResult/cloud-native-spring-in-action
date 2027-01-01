# Run Polar Bookshop with Tilt

Start the [local platform](../../../README.md#start-the-local-platform) first.\
Run the following commands from the `polar-deployment` repository root.

## Check out the application repositories

The aggregate Tiltfile includes the four local Tiltfiles by relative path.\
Clone the `main` branches you still need into sibling directories of `polar-deployment`.

```bash
(cd .. && git clone --branch main git@github.com:fResult-PolarBookshop/config-service.git)
(cd .. && git clone --branch main git@github.com:fResult-PolarBookshop/catalog-service.git)
(cd .. && git clone --branch main git@github.com:fResult-PolarBookshop/order-service.git)
(cd .. && git clone --branch main git@github.com:fResult-PolarBookshop/edge-service.git)
```

Config Service fetches its configuration from GitHub at startup.\
The cluster needs access to the [configuration repository](https://github.com/fResult-PolarBookshop/config-repo).

## Start the applications with Tilt

```bash
tilt up --context polar --namespace default -f kubernetes/applications/development/Tiltfile
```

The first run can take several minutes while Tilt builds the four application images and loads them into Minikube.\
Wait for Config, Catalog, Order, and Edge to show green in the [Tilt UI](http://localhost:10350).

## Deploy and test the Gateway

Apply the Gateway and the Edge HTTPRoute in the `default` namespace alongside the Edge Service deployed by Tilt.

```bash
kubectl --context polar --namespace default apply -f kubernetes/platform/development/gateway/gateway.yml
kubectl --context polar --namespace default apply -f ../edge-service/k8s/httproute.yml
kubectl --context polar --namespace default wait --for=condition=Programmed --timeout=2m gateway/polar-gateway
kubectl --context polar --namespace default describe httproute edge-route
```

Under the route's status for `polar-gateway`, check that both `Accepted` and `ResolvedRefs` are `True`.\
If the Gateway is waiting for a LoadBalancer address, run `minikube tunnel --profile polar` in a separate terminal and repeat the checks.\
[Minikube LoadBalancer access](https://minikube.sigs.k8s.io/docs/handbook/accessing/#loadbalancer-access)

In a separate terminal, forward the generated NGINX Service's HTTP port.

```bash
kubectl --context polar --namespace default port-forward svc/polar-gateway-nginx 8080:80
```

Keep the port-forward running and verify that `/books` returns `200 OK` with the two sample books, ISBNs `1234567891` and `1234567892`.

```bash
curl --fail-with-body -i http://localhost:8080/books
```

Follow the [teardown instructions](../../../README.md#tear-down-the-local-environment) when you finish.

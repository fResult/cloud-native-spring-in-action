package com.polarbookshop.edgeservice.web.fixture

import io.github.resilience4j.circuitbreaker.CallNotPermittedException
import io.github.resilience4j.circuitbreaker.CircuitBreaker
import java.io.IOException
import java.net.ConnectException
import java.util.concurrent.TimeoutException

private val dummyCircuitBreaker = CircuitBreaker.ofDefaults("testCircuitBreaker")
private val circuitOpenEx = CallNotPermittedException.createCallNotPermittedException(dummyCircuitBreaker)

enum class FailureResponseTestCase(
    private val description: String,
    val failureCause: Throwable?,
    val expectedReason: String,
) {
    CIRCUIT_OPEN("catalog-service circuit breaker is open", circuitOpenEx, "CIRCUIT_OPEN"),
    CATALOG_TIMEOUT("catalog-service response times out", TimeoutException("timed out"), "CATALOG_TIMEOUT"),
    CONNECTION_REFUSED("catalog-service refuses connection", ConnectException("Connection refused"), "CONNECTION_REFUSED"),
    PREMATURE_CLOSE("catalog-service drops connection unexpectedly", IOException("Connection prematurely close"), "SERVICE_UNAVAILABLE"),
    UNKNOWN_FAILURE("catalog-service falls back without explicit exception", null, "SERVICE_UNAVAILABLE"),
    ;

    override fun toString() = "$description -> reason: $expectedReason"
}

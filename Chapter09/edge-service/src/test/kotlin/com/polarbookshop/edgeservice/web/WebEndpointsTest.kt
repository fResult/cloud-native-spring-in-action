package com.polarbookshop.edgeservice.web

import io.github.resilience4j.circuitbreaker.CallNotPermittedException
import io.github.resilience4j.circuitbreaker.CircuitBreaker
import org.junit.jupiter.api.TestInstance
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.Arguments
import org.junit.jupiter.params.provider.Arguments.arguments
import org.junit.jupiter.params.provider.MethodSource
import org.springframework.cloud.gateway.support.ServerWebExchangeUtils.CIRCUITBREAKER_EXECUTION_EXCEPTION_ATTR
import org.springframework.http.HttpStatus
import org.springframework.http.MediaType
import org.springframework.test.web.reactive.server.WebTestClient
import org.springframework.test.web.reactive.server.expectBodyList
import org.springframework.web.reactive.function.server.RouterFunctions
import org.springframework.web.server.WebFilter
import org.springframework.web.server.handler.FilteringWebHandler
import java.io.IOException
import java.net.ConnectException
import java.util.concurrent.TimeoutException

@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class WebEndpointsTest {
    private val endpoints = WebEndpoints()

    private fun exceptionToReasonProvider(): List<Arguments> {
        val dummyCircuitBreaker = CircuitBreaker.ofDefaults("testCircuitBreaker")
        val circuitOpenEx = CallNotPermittedException.createCallNotPermittedException(dummyCircuitBreaker)

        return listOf(
            arguments(circuitOpenEx, "CIRCUIT_OPEN"),
            arguments(TimeoutException("timed out"), "CATALOG_TIMEOUT"),
            arguments(ConnectException("Connection refused"), "CONNECTION_REFUSED"),
            arguments(IOException("Premature close"), "SERVICE_UNAVAILABLE"),
            arguments(null, "SERVICE_UNAVAILABLE"),
        )
    }

    private fun fallbackClientWhenCatalogFailedWith(failureCause: Throwable?): WebTestClient {
        val injectFailureCauseFilter =
            WebFilter { exchange, chain ->
                failureCause?.also { cause ->
                    exchange.attributes[CIRCUITBREAKER_EXECUTION_EXCEPTION_ATTR] = cause
                }
                chain.filter(exchange)
            }

        val handler = FilteringWebHandler(RouterFunctions.toWebHandler(endpoints.routers()), listOf(injectFailureCauseFilter))

        return WebTestClient.bindToWebHandler(handler).build()
    }

    @MethodSource("exceptionToReasonProvider")
    @ParameterizedTest(name = "when GET /catalog-fallback with {0}, returns 200 empty list and reason={1}")
    fun `when GET catalog-fallback, then returns 200 empty list with X-Fallback-Reason`(
        exception: Throwable?,
        expectedReason: String,
    ) {
        // Given
        val expectedBooksSize = 0

        // When
        val response =
            fallbackClientWhenCatalogFailedWith(exception)
                .get()
                .uri("/catalog-fallback")
                .exchange()

        // Then
        response
            .expectStatus()
            .isOk
            .expectHeader()
            .valueEquals("X-Fallback-Reason", expectedReason)
            .expectBodyList<Any>()
            .hasSize(expectedBooksSize)
    }

    @ParameterizedTest(name = "when POST /catalog-fallback, then 503 ProblemDetail with {0} returns 503 ProblemDetail with cause={1}")
    @MethodSource("exceptionToReasonProvider")
    fun `when POST catalog-fallback, then return 503 ProblemDetail with cause`(
        exception: Throwable?,
        expectedCause: String,
    ) {
        // Given
        val expectedStatus = HttpStatus.SERVICE_UNAVAILABLE

        // When
        val response =
            fallbackClientWhenCatalogFailedWith(exception)
                .post()
                .uri("/catalog-fallback")
                .exchange()

        // Then
        response
            .expectStatus()
            .isEqualTo(expectedStatus)
            .expectHeader()
            .contentType(MediaType.APPLICATION_PROBLEM_JSON)
            .expectBody()
            .jsonPath("$.status")
            .isEqualTo(expectedStatus.value())
            .jsonPath("$.detail")
            .isEqualTo("Catalog Service is temporarily unavailable. Please try again later.")
            .jsonPath("$.cause")
            .isEqualTo(expectedCause)
            .jsonPath("$.timestamp")
            .isNotEmpty
    }
}

package com.polarbookshop.edgeservice.web

import com.polarbookshop.edgeservice.web.fixture.FailureResponseTestCase
import org.junit.jupiter.api.Nested
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.EnumSource
import org.springframework.cloud.gateway.support.ServerWebExchangeUtils.CIRCUITBREAKER_EXECUTION_EXCEPTION_ATTR
import org.springframework.http.HttpStatus
import org.springframework.http.MediaType
import org.springframework.test.web.reactive.server.WebTestClient
import org.springframework.test.web.reactive.server.expectBodyList
import org.springframework.web.reactive.function.server.RouterFunctions
import org.springframework.web.server.WebFilter
import org.springframework.web.server.handler.FilteringWebHandler

class WebEndpointsTest {
    private val endpoints = WebEndpoints()

    private fun fallbackClientWhenCatalogFailedWith(failureCause: Throwable?): WebTestClient {
        val injectFailureCauseFilter =
            WebFilter { exchange, chain ->
                failureCause?.let { cause ->
                    exchange.attributes[CIRCUITBREAKER_EXECUTION_EXCEPTION_ATTR] = cause
                }
                chain.filter(exchange)
            }

        val handler = FilteringWebHandler(RouterFunctions.toWebHandler(endpoints.routers()), listOf(injectFailureCauseFilter))

        return WebTestClient.bindToWebHandler(handler).build()
    }

    @Nested
    inner class GivenCatalogBrowsingFallback {
        private fun WebTestClient.browseCatalogFallback() = this.get().uri("/catalog-fallback").exchange()

        @EnumSource(FailureResponseTestCase::class)
        @ParameterizedTest(name = "when {0}, then degrade gracefully to empty catalog")
        fun `when catalog browsing fallback, then returns 200 empty list with X-Fallback-Reason`(testCase: FailureResponseTestCase) {
            // Given
            val expectedNoBooksReturned = 0

            val catalogClient = fallbackClientWhenCatalogFailedWith(testCase.failureCause)

            // When
            val response = catalogClient.browseCatalogFallback()

            // Then
            response
                .expectStatus()
                .isOk
                .expectHeader()
                .valueEquals("X-Fallback-Reason", testCase.expectedReason)
                .expectBodyList<Any>()
                .hasSize(expectedNoBooksReturned)
        }
    }

    @Nested
    inner class GivenCatalogPublishingFallback {
        private fun WebTestClient.publishBookFallback() = this.post().uri("/catalog-fallback").exchange()

        @EnumSource(FailureResponseTestCase::class)
        @ParameterizedTest(name = "when {0}, then reject publishing with 503 problem detail")
        fun `when catalog publishing fallback, then returns 503 ProblemDetail with cause`(testCase: FailureResponseTestCase) {
            // Given
            val expectedFailureStatus = HttpStatus.SERVICE_UNAVAILABLE

            val catalogClient = fallbackClientWhenCatalogFailedWith(testCase.failureCause)

            // When
            val response = catalogClient.publishBookFallback()
            // Then
            response
                .expectStatus()
                .isEqualTo(expectedFailureStatus)
                .expectHeader()
                .contentType(MediaType.APPLICATION_PROBLEM_JSON)
                .expectBody()
                .jsonPath("$.status")
                .isEqualTo(expectedFailureStatus.value())
                .jsonPath("$.detail")
                .isEqualTo("Catalog Service is temporarily unavailable. Please try again later.")
                .jsonPath("$.cause")
                .isEqualTo(testCase.expectedReason)
                .jsonPath("$.timestamp")
                .isNotEmpty
        }
    }
}

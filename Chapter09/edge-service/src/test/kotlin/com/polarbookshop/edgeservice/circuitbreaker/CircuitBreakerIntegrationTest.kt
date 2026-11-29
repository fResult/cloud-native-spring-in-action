package com.polarbookshop.edgeservice.circuitbreaker

import com.polarbookshop.edgeservice.config.ServerMockConfiguration
import com.polarbookshop.edgeservice.config.TestcontainersConfiguration
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.QueueDispatcher
import mockwebserver3.RecordedRequest
import mockwebserver3.SocketEffect
import org.junit.jupiter.api.Nested
import org.junit.jupiter.api.Tag
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.test.web.server.LocalServerPort
import org.springframework.context.annotation.Import
import org.springframework.http.HttpStatus
import org.springframework.http.MediaType
import org.springframework.test.web.reactive.server.WebTestClient
import org.springframework.test.web.reactive.server.expectBodyList
import java.util.concurrent.TimeUnit
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.time.Duration.Companion.seconds
import kotlin.time.toJavaDuration

@Tag("integration")
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Import(TestcontainersConfiguration::class, ServerMockConfiguration::class)
class CircuitBreakerIntegrationTest(
    @param:Autowired
    private val mockCatalogServer: MockWebServer,
    @param:Autowired
    private val mockOrderServer: MockWebServer,
    @param:Autowired
    private val circuitBreakerRegistry: CircuitBreakerRegistry,
    @param:LocalServerPort
    private val port: Int,
) {
    private val catalogBreaker = circuitBreakerRegistry.circuitBreaker("catalogCircuitBreaker")
    private val orderBreaker = circuitBreakerRegistry.circuitBreaker("orderCircuitBreaker")

    private val webClient: WebTestClient by lazy {
        WebTestClient
            .bindToServer()
            .baseUrl("http://localhost:$port")
            .responseTimeout(15.seconds.toJavaDuration())
            .build()
    }

    @BeforeTest
    fun setUp() {
        catalogBreaker.reset()
        orderBreaker.reset()
        mockCatalogServer.dispatcher = QueueDispatcher()
        mockOrderServer.dispatcher = QueueDispatcher()
    }

    private fun givenCatalogDropsConnectionMidStream(times: Int) {
        val dropResponse =
            MockResponse
                .Builder()
                .code(HttpStatus.OK.value())
                .body("""[{"isbn":"1234567890","title":"Domain-Driven Design"}]""")
                .onResponseStart(SocketEffect.CloseSocket())
                .build()

        repeat(times) { mockCatalogServer.enqueue(dropResponse) }
    }

    private fun givenCatalogRespondsTooSlowly(
        delayMs: Long = 450,
        times: Int = 4,
    ) {
        val delayedResponse =
            MockResponse
                .Builder()
                .code(HttpStatus.OK.value())
                .headersDelay(delayMs, TimeUnit.MILLISECONDS)
                .body("""[{"isbn":"1234567890","title":"Slow Catalog"}]""")
                .build()

        repeat(times) { mockCatalogServer.enqueue(delayedResponse) }
    }

    private fun givenCatalogIsDown(times: Int = 1) {
        val immediateDisconnectResponse = MockResponse.Builder().onRequestStart(SocketEffect.CloseSocket()).build()

        repeat(times) { mockCatalogServer.enqueue(immediateDisconnectResponse) }
    }

    private fun givenOrderServiceAlwaysReturns(status: HttpStatus) {
        mockOrderServer.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest) = MockResponse(code = status.value())
            }
    }

    @Nested
    inner class GivenCatalogBrowsing {
        private fun browseCatalog() = webClient.get().uri("/books").exchange()

        @Test
        fun `when catalog-service drops connection after retries, then degrade gracefully to empty catalog`() {
            // Given
            val expectedFallbackReason = "SERVICE_UNAVAILABLE"
            val initialCount = 1
            val retriesCount = 3
            val expectedTotalAttempts = initialCount + retriesCount

            val requestCountBefore = mockCatalogServer.requestCount
            givenCatalogDropsConnectionMidStream(times = expectedTotalAttempts)

            // When
            val response = browseCatalog()

            // Then
            response
                .expectStatus()
                .isOk
                .expectHeader()
                .valueEquals("X-Fallback-Reason", expectedFallbackReason)
                .expectBodyList<Any>()
                .hasSize(0)

            val actualRequestsSent = mockCatalogServer.requestCount - requestCountBefore

            assertEquals(expectedTotalAttempts, actualRequestsSent)
            assertEquals(1, catalogBreaker.metrics.numberOfFailedCalls)
        }

        @Test
        fun `when catalog-service takes too long to respond, then cut off and degrade gracefully with timeout reason`() {
            // Given
            val expectedFallbackReason = "CATALOG_TIMEOUT"
            givenCatalogRespondsTooSlowly(delayMs = 450, times = 4)

            // When
            val response = browseCatalog()

            // Then
            response
                .expectStatus()
                .isOk
                .expectHeader()
                .valueEquals("X-Fallback-Reason", expectedFallbackReason)
                .expectBodyList<Any>()
                .hasSize(0)

            assertEquals(1, catalogBreaker.metrics.numberOfFailedCalls)
        }

        @Test
        fun `when catalog circuit breaker is open, then short circuit without calling catalog-service`() {
            // Given
            val expectedFallbackReason = "CIRCUIT_OPEN"

            val requestCountBefore = mockCatalogServer.requestCount
            catalogBreaker.transitionToOpenState()

            // When
            val response = browseCatalog()

            // Then
            response
                .expectStatus()
                .isOk
                .expectHeader()
                .valueEquals("X-Fallback-Reason", expectedFallbackReason)
                .expectBodyList<Any>()
                .hasSize(0)

            assertEquals(requestCountBefore, mockCatalogServer.requestCount)
            assertEquals(1, catalogBreaker.metrics.numberOfNotPermittedCalls)
        }
    }

    @Nested
    inner class GivenCatalogPublishing {
        private fun publishBook(isbn: String = "0321834577") =
            webClient
                .post()
                .uri("/books")
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue("""{"isbn":"$isbn","title":"Implementing DDD","author":"Vaughn Vernon","price":45.00}""")
                .exchange()

        @Test
        fun `when catalog-service is down, then fail fast without retry and return 503 problem detail`() {
            // Given
            val expectedRequestCountWithoutRetry = 1
            val expectedStatus = HttpStatus.SERVICE_UNAVAILABLE

            val requestCountBefore = mockCatalogServer.requestCount
            givenCatalogIsDown()

            // When
            val response = publishBook()

            // Then
            response
                .expectStatus()
                .isEqualTo(expectedStatus.value())
                .expectHeader()
                .contentType(MediaType.APPLICATION_PROBLEM_JSON_VALUE)
                .expectBody()
                .jsonPath("$.status")
                .isEqualTo(expectedStatus.value())
                .jsonPath("$.cause")
                .isEqualTo("SERVICE_UNAVAILABLE")

            val actualRequestsSent = mockCatalogServer.requestCount - requestCountBefore

            assertEquals(expectedRequestCountWithoutRetry, actualRequestsSent)
            assertEquals(1, catalogBreaker.metrics.numberOfFailedCalls)
        }

        @Test
        fun `when catalog-service times out, then reject with 503 and timeout cause`() {
            // Given
            val expectedStatus = HttpStatus.SERVICE_UNAVAILABLE
            val expectedCause = "CATALOG_TIMEOUT"

            givenCatalogRespondsTooSlowly(delayMs = 450, times = 1)

            // When
            val response = publishBook("9780132350884")

            // Then
            response
                .expectStatus()
                .isEqualTo(expectedStatus)
                .expectHeader()
                .contentType(MediaType.APPLICATION_PROBLEM_JSON)
                .expectBody()
                .jsonPath("$.status")
                .isEqualTo(expectedStatus.value())
                .jsonPath("$.cause")
                .isEqualTo(expectedCause)
        }
    }

    @Nested
    inner class GivenOrderBrowsing {
        private fun browseOrders() = webClient.get().uri("/orders").exchange()

        @Test
        fun `when order-service is unavailable, then retry 3 times before propagating 503 error`() {
            // Given
            val expectedStatus = HttpStatus.SERVICE_UNAVAILABLE
            val initialAttempt = 1
            val retryAttempts = 3
            val expectedTotalAttempts = initialAttempt + retryAttempts

            val requestCountBefore = mockOrderServer.requestCount
            givenOrderServiceAlwaysReturns(expectedStatus)

            // When
            val response = browseOrders()

            // Then
            response.expectStatus().isEqualTo(expectedStatus)

            val actualRequestsSent = mockOrderServer.requestCount - requestCountBefore
            assertEquals(expectedTotalAttempts, actualRequestsSent)
        }
    }

    @Nested
    inner class GivenOrderPlacement {
        private fun placeOrder(
            isbn: String = "1987654321",
            quantity: Int = 1,
        ) = webClient
            .post()
            .uri("/orders")
            .contentType(MediaType.APPLICATION_JSON)
            .bodyValue("""{"isbn":"$isbn","quantity":$quantity}""")
            .exchange()

        @Test
        fun `when order-service is unavailable during order placement, then fail fast without retry`() {
            // Given
            val expectedRequestCountWithoutRetry = 1

            val requestCountBefore = mockOrderServer.requestCount
            givenOrderServiceAlwaysReturns(HttpStatus.SERVICE_UNAVAILABLE)

            // When
            val response = placeOrder()

            // Then
            response.expectStatus().isEqualTo(HttpStatus.SERVICE_UNAVAILABLE)

            val actualRequestsSent = mockOrderServer.requestCount - requestCountBefore
            assertEquals(expectedRequestCountWithoutRetry, actualRequestsSent)
        }
    }
}

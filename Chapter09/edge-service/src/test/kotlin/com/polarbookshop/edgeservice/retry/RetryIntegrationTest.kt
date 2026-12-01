package com.polarbookshop.edgeservice.retry

import com.polarbookshop.edgeservice.config.ServerMockConfiguration
import com.polarbookshop.edgeservice.config.TestcontainersConfiguration
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.QueueDispatcher
import mockwebserver3.RecordedRequest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Nested
import org.junit.jupiter.api.Tag
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.test.web.server.LocalServerPort
import org.springframework.context.annotation.Import
import org.springframework.http.HttpStatus
import org.springframework.http.MediaType
import org.springframework.test.web.reactive.server.WebTestClient
import kotlin.time.Duration.Companion.seconds
import kotlin.time.toJavaDuration

@Tag("integration")
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Import(TestcontainersConfiguration::class, ServerMockConfiguration::class)
class RetryIntegrationTest(
    @param:Autowired private val mockOrderServer: MockWebServer,
    @param:LocalServerPort private val port: Int,
) {
    private val webClient: WebTestClient by lazy {
        WebTestClient
            .bindToServer()
            .baseUrl("http://localhost:$port")
            .responseTimeout(15.seconds.toJavaDuration())
            .build()
    }

    @BeforeEach
    fun setUp() {
        mockOrderServer.dispatcher = QueueDispatcher()
    }

    private fun givenOrderServiceAlwaysReturns(status: HttpStatus) {
        mockOrderServer.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest) = MockResponse(code = status.value())
            }
    }

    @Nested
    inner class GivenOrderBrowsing {
        @Test
        fun `when order-service is unavailable on GET, then retry 3 times before propagating 503 error`() {
            // Given
            val initialAttempt = 1
            val retryAttempts = 3
            val expectedTotalAttempts = initialAttempt + retryAttempts

            val requestCountBefore = mockOrderServer.requestCount
            givenOrderServiceAlwaysReturns(HttpStatus.SERVICE_UNAVAILABLE)

            // When
            val response =
                webClient
                    .get()
                    .uri("/orders")
                    .exchange()
            val actualOrderInquiryAttempts = mockOrderServer.requestCount - requestCountBefore

            // Then
            response.expectStatus().isEqualTo(HttpStatus.SERVICE_UNAVAILABLE)

            assertEquals(expectedTotalAttempts, actualOrderInquiryAttempts)
        }
    }

    @Nested
    inner class GivenOrderPlacement {
        @Test
        fun `when order-service is unavailable on POST, then fail fast without retry`() {
            // Given
            val expectedTotalAttempts = 1 // Non-idempotent method should not retry

            val requestCountBefore = mockOrderServer.requestCount
            givenOrderServiceAlwaysReturns(HttpStatus.SERVICE_UNAVAILABLE)

            // When
            val response =
                webClient
                    .post()
                    .uri("/orders")
                    .contentType(MediaType.APPLICATION_JSON)
                    .bodyValue("""{"isbn":"1987654321","quantity":1}""")
                    .exchange()

            val actualOrderPlacementAttempts = mockOrderServer.requestCount - requestCountBefore

            // Then
            response.expectStatus().isEqualTo(HttpStatus.SERVICE_UNAVAILABLE)
            assertEquals(expectedTotalAttempts, actualOrderPlacementAttempts)
        }
    }
}

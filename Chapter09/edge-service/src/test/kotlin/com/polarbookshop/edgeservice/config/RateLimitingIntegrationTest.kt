package com.polarbookshop.edgeservice.config

import org.junit.jupiter.api.Nested
import org.junit.jupiter.api.Tag
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.test.web.server.LocalServerPort
import org.springframework.context.annotation.Import
import org.springframework.data.redis.core.ReactiveStringRedisTemplate
import org.springframework.test.web.reactive.server.WebTestClient
import kotlin.test.BeforeTest
import kotlin.test.Test

@Tag("integration")
@Import(TestcontainersConfiguration::class, GatewayMockConfiguration::class)
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class RateLimitingIntegrationTest(
    @param:Autowired
    private val redisTemplate: ReactiveStringRedisTemplate,
    @param:LocalServerPort
    private val port: Int = 0,
) {
    private val webClient: WebTestClient by lazy {
        WebTestClient.bindToServer().baseUrl("http://localhost:$port").build()
    }

    @BeforeTest
    fun resetRateLimiterTokens() {
        redisTemplate.execute { connection -> connection.serverCommands().flushAll() }.blockLast()
    }

    @Nested
    inner class GivenClientWithQuota {
        @Test
        fun `when a client has quota, then accepts the request and reports remaining quota`() {
            webClient
                .get()
                .uri("/books")
                .exchange()
                .expectStatus()
                .isOk
                .expectHeader()
                .valueEquals("X-RateLimit-Remaining", "1")
        }
    }
}

package com.polarbookshop.edgeservice.config

import com.polarbookshop.edgeservice.testsupport.http.httpUri
import mockwebserver3.MockWebServer
import org.springframework.boot.test.context.TestConfiguration
import org.springframework.context.annotation.Bean
import org.springframework.test.context.DynamicPropertyRegistrar

@TestConfiguration(proxyBeanMethods = false)
class ServerMockConfiguration {
    @Bean(destroyMethod = "close")
    fun mockCatalogServer() = MockWebServer().apply { start() }

    @Bean(destroyMethod = "close")
    fun mockOrderServer() = MockWebServer().apply { start() }

    @Bean
    fun registerServiceUrl(
        mockCatalogServer: MockWebServer,
        mockOrderServer: MockWebServer,
    ) = DynamicPropertyRegistrar { registry ->
        registry.add("POLAR_CATALOG_SERVICE_URI", mockCatalogServer::httpUri)
        registry.add("POLAR_ORDER_SERVICE_URI", mockOrderServer::httpUri)
    }

    @Bean
    fun scaleDownResilienceTimings(): DynamicPropertyRegistrar =
        { registry ->
            registry.add("RETRY_FIRST_BACKOFF") { "10ms" }
            registry.add("RETRY_MAX_BACKOFF") { "50ms" }

            registry.add("GATEWAY_CONNECT_TIMEOUT") { 100 }
            registry.add("GATEWAY_RESPONSE_TIMEOUT") { "300ms" }

            registry.add("TIME_LIMITER_DEFAULT_TIMEOUT") { "300ms" }
        }
}

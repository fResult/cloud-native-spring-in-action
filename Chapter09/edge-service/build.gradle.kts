import org.springframework.boot.buildpack.platform.build.PullPolicy
import org.springframework.boot.gradle.tasks.bundling.BootBuildImage

plugins {
    kotlin("jvm") version "2.4.21"
    kotlin("plugin.spring") version "2.4.21"
    id("org.springframework.boot") version "4.2.0"
    id("io.spring.dependency-management") version "1.1.7"
    id("com.diffplug.spotless") version "8.12.0"
}

group = "com.polarbookshop"
version = "0.0.1-SNAPSHOT"
description = "API gateway and cross-cutting concerns."

java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(25)
    }
}

repositories {
    mavenCentral()
}

// === Explicit dependency versions ===
extra["mockkVersion"] = "1.14.12"
extra["springMockKVersion"] = "5.0.1"

// === Explicit BOM selection ===
extra["springCloudVersion"] = "2026.0.0"
extra["okhttp.version"] = "5.5.1"

dependencies {
    implementation("org.springframework.boot:spring-boot-starter-actuator")
    implementation("org.springframework.boot:spring-boot-starter-data-redis-reactive")
    implementation("org.springframework.boot:spring-boot-starter-session-data-redis")
    implementation("org.springframework.cloud:spring-cloud-starter-config")
    implementation("io.projectreactor.kotlin:reactor-kotlin-extensions")
    implementation("org.jetbrains.kotlin:kotlin-reflect")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-reactor")
    implementation("org.springframework.cloud:spring-cloud-starter-circuitbreaker-reactor-resilience4j")
    implementation("org.springframework.cloud:spring-cloud-starter-gateway-server-webflux")
    developmentOnly("org.springframework.boot:spring-boot-devtools")
    testImplementation("org.springframework.boot:spring-boot-starter-actuator-test")
    testImplementation("org.springframework.boot:spring-boot-starter-data-redis-reactive-test")
    testImplementation("org.springframework.boot:spring-boot-starter-session-data-redis-test")
    testImplementation("org.springframework.boot:spring-boot-testcontainers")
    testImplementation("io.projectreactor:reactor-test")
    testImplementation("org.jetbrains.kotlin:kotlin-test-junit5")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test")
    testImplementation("org.testcontainers:testcontainers-junit-jupiter")
    testImplementation("com.squareup.okhttp3:mockwebserver3-junit5")
    testImplementation("io.mockk:mockk-jvm:${property("mockkVersion")}")
    testImplementation("io.mockk:mockk-bdd:${property("mockkVersion")}")
    testImplementation("com.ninja-squad:springmockk:${property("springMockKVersion")}")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

dependencyManagement {
    imports {
        mavenBom("org.springframework.cloud:spring-cloud-dependencies:${property("springCloudVersion")}")
    }
}

spotless {
    kotlin {
        ktlint()

        target("**/*.kt")
        targetExclude("**/build/**")

        trimTrailingWhitespace()
        leadingTabsToSpaces()
        endWithNewline()
    }

    kotlinGradle {
        ktlint()
        target("*.gradle.kts", "settings.gradle.kts")
    }

    format("yaml") {
        target("src/**/*.yaml", "src/**/*.yml")
        trimTrailingWhitespace()
        endWithNewline()
    }
}

tasks.withType<BootBuildImage> {
    imageName = "${projectDir.name}:${project.version}"
    val tiltDev = providers.gradleProperty("tiltDev").isPresent
    val jvmVersion =
        java.toolchain.languageVersion
            .get()
            .toString()
    if (tiltDev) {
        builder = "paketobuildpacks/builder-jammy-buildpackless-tiny"
        buildpacks = listOf("docker://paketobuildpacks/java:latest")
        runImage = "edge-service-tilt-run:local"
        // Keep the locally built dev run image but pull missing builder/buildpack images.
        pullPolicy = PullPolicy.IF_NOT_PRESENT
    }
    environment =
        mapOf(
            "BP_JVM_VERSION" to jvmVersion,
            "BP_LIVE_RELOAD_ENABLED" to if (tiltDev) "true" else "false",
        )

    docker {
        publishRegistry {
            username = providers.gradleProperty("registryUsername")
            password = providers.gradleProperty("registryToken")
            url = providers.gradleProperty("registryUrl")
        }
    }
}

kotlin {
    compilerOptions {
        freeCompilerArgs.addAll("-Xjsr305=strict")
    }
}

tasks.withType<Test> {
    useJUnitPlatform()

    // Tests use local application properties and provision PostgreSQL only.
    // Disable the Config Client because this test suite does not provision a Config Server.
    systemProperty("spring.cloud.config.enabled", "false")
}

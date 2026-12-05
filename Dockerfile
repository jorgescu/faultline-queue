FROM maven:3.10.0-eclipse-temurin-27@sha256:a83dca2f65c72ace081f55a63231adbd6d88741caa4fdc68f7d5c9e450d1070c AS build
WORKDIR /build
COPY pom.xml .
COPY src src
RUN mvn -B -ntp -DskipTests package

FROM eclipse-temurin:21-jre-jammy@sha256:a1f290685211bdddc1bae17d9de360807e6e2c21db84111d9420416786905e9c
WORKDIR /opt/faultline
COPY --from=build /build/target/faultline-queue-1.0.0.jar service.jar
USER 10001:10001
ENTRYPOINT ["java","-jar","/opt/faultline/service.jar"]
CMD ["all"]

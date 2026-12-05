FROM maven:3.9.9-eclipse-temurin-21@sha256:3a4ab3276a087bf276f79cae96b1af04f53731bec53fb2e651aca79e4b10211e AS build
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

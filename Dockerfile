FROM maven:3.9.9-eclipse-temurin-21@sha256:3a4ab3276a087bf276f79cae96b1af04f53731bec53fb2e651aca79e4b10211e AS build
WORKDIR /build
COPY pom.xml .
COPY src src
RUN mvn -B -ntp -DskipTests package

FROM eclipse-temurin:25-jre-jammy@sha256:1c6798886da1ae157e6c751cedb80eacf15d883e651ffe9acdcc534c19f482de
WORKDIR /opt/faultline
COPY --from=build /build/target/faultline-queue-1.0.0.jar service.jar
USER 10001:10001
ENTRYPOINT ["java","-jar","/opt/faultline/service.jar"]
CMD ["all"]

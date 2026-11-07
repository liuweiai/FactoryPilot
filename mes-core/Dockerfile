FROM maven:3.9.9-eclipse-temurin-21 AS build
WORKDIR /app
COPY pom.xml .
COPY src ./src
RUN mvn -B -DskipTests package

FROM eclipse-temurin:21-jre-alpine
RUN addgroup -S factorypilot && adduser -S -G factorypilot factorypilot
WORKDIR /app
COPY --from=build /app/target/mes-core-0.2.0.jar app.jar
RUN mkdir -p /app/data && chown -R factorypilot:factorypilot /app
USER factorypilot
EXPOSE 8082
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=60", "-Xlog:gc*:stdout:time,level,tags", "-jar", "/app/app.jar"]

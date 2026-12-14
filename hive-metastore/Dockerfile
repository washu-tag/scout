# Apache's standalone Hive metastore plus the jars from build.gradle and Scout's config
# templates, which read the chart's HIVE_METASTORE_* and S3_* variables.
FROM amazoncorretto:21-alpine AS jars

WORKDIR /app
COPY gradlew build.gradle settings.gradle ./
COPY gradle gradle
# Only build/jars leaves this stage; drop Gradle's own cache from the layer.
RUN ./gradlew --no-daemon --quiet copyJars && rm -rf /root/.gradle


FROM apache/hive:standalone-metastore-4.2.1

USER root
# Apache's scripts fix the heap (1G in the entrypoint, else 256M) whatever the pod's
# memory limit. Size it from the limit instead (HADOOP_CLIENT_OPTS below), unless
# HADOOP_HEAPSIZE is set; the grep fails the build if a new base changes either line.
# S3A's hadoop-aws comes from the base's own Hadoop, so it always matches.
RUN microdnf upgrade -y --nodocs && microdnf clean all \
    && sed -i 's/ -Xmx1G / /' /entrypoint.sh \
    && sed -i '/^export HADOOP_HEAPSIZE=/d' /opt/hive/bin/metastore-config.sh \
    && ! grep -q -E 'Xmx|HADOOP_HEAPSIZE' /entrypoint.sh /opt/hive/bin/metastore-config.sh \
    && mkdir -p /opt/hive/auxlib \
    && cp /opt/hadoop/share/hadoop/tools/lib/hadoop-aws-*.jar /opt/hive/auxlib/
# The base pins Temurin 21.0.3; take the current 21 JRE.
COPY --from=eclipse-temurin:21.0.13_9-jre-ubi9-minimal /opt/java/openjdk /opt/java/openjdk
# Drop the trust anchors the compromised intermediates chain to (CVE-2026-91403)
# until the JDK's cacerts is fixed upstream. Fails the build if either survives.
RUN ks="$(java -XshowSettings:properties -version 2>&1 | sed -n 's/^ *java.home = //p')/lib/security/cacerts" \
    && bad() { out="$(keytool -list -v -keystore "$ks" -storepass changeit 2>&1)" || { printf '%s\n' "$out" >&2; return 1; }; \
         case "$out" in *"Alias name: "*"Owner: CN="*) ;; *) printf 'unexpected keytool output for %s\n%s\n' "$ks" "$out" >&2; return 1 ;; esac; \
         printf '%s\n' "$out" | while IFS= read -r l; do \
           case "$l" in "Alias name: "*) a=${l#Alias name: } ;; \
             "Owner: "*"emSign ECC Root CA - G3"*|"Owner: "*"AAA Certificate Services"*) printf '%s\n' "$a" ;; esac; \
         done; } \
    && aliases="$(bad)" \
    && printf '%s\n' "$aliases" | while IFS= read -r a; do [ -z "$a" ] || keytool -delete -alias "$a" -keystore "$ks" -storepass changeit; done \
    && left="$(bad)" \
    && { [ -z "$left" ] || { printf 'anchors still in %s: %s\n' "$ks" "$left" >&2; exit 1; }; }

# DB_DRIVER is the entrypoint's schematool -dbType (default derby).
ENV DB_DRIVER=postgres \
    HADOOP_CLIENT_OPTS=-XX:MaxRAMPercentage=50 \
    METASTORE_AUX_JARS_PATH=/opt/hive/auxlib
COPY --from=jars /app/build/jars/ /opt/hive/auxlib/
COPY conf/ /opt/hive/conf/

USER hive

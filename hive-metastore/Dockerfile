# Apache's standalone Hive metastore plus the jars Scout needs (Postgres driver, S3A's
# AWS SDK modules, the AWS JDBC wrapper) and Scout's config templates, which read the
# chart's HIVE_METASTORE_* and S3_* variables.
FROM gradle:9.8.0-jdk21 AS jars

WORKDIR /app
COPY build.gradle settings.gradle ./
RUN gradle --no-daemon --quiet copyJars


FROM apache/hive:standalone-metastore-4.2.1

USER root
RUN microdnf upgrade -y --nodocs && microdnf clean all
# Apache's scripts fix the heap (1G in the entrypoint, else 256M) whatever the pod's
# memory limit. Size it from the limit instead, unless HADOOP_HEAPSIZE is set; the grep
# fails the build if a new base changes either line.
RUN sed -i 's/ -Xmx1G / /' /entrypoint.sh \
    && sed -i '/^export HADOOP_HEAPSIZE=/d' /opt/hive/bin/metastore-config.sh \
    && ! grep -q -E 'Xmx|HADOOP_HEAPSIZE' /entrypoint.sh /opt/hive/bin/metastore-config.sh
# The base pins Temurin 21.0.3; take the current 21 JRE.
COPY --from=eclipse-temurin:21.0.13_9-jre-ubi9-minimal /opt/java/openjdk /opt/java/openjdk

# DB_DRIVER is the entrypoint's schematool -dbType (default derby). The launcher puts
# METASTORE_AUX_JARS_PATH on the classpath after lib/. hadoop-aws comes from the base's
# own Hadoop, so it always matches.
ENV DB_DRIVER=postgres \
    HADOOP_CLIENT_OPTS=-XX:MaxRAMPercentage=50 \
    METASTORE_AUX_JARS_PATH=/opt/hive/auxlib
COPY --from=jars /app/build/jars/ /opt/hive/auxlib/
RUN cp /opt/hadoop/share/hadoop/tools/lib/hadoop-aws-*.jar /opt/hive/auxlib/
COPY conf/ /opt/hive/conf/

USER hive

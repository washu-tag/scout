FROM spark:4.2.0-scala2.13-java21-python3-ubuntu

# Hive 3.1.3 metastore client for Spark's isolated client loader (see the
# chart's spark-defaults). Spark's builtin 2.3.10 client fails against a Hive 4
# metastore (get_table was removed); 3.1.3 makes the Delta catalog calls against
# 3.x and 4.x. These are the jars those calls load, not Spark's full Maven
# resolution, so Hive-format (SerDe) table writes would fail. libthrift 0.9.3-1,
# Guava, commons-io and commons-lang3 are newer than Spark's picks, for their
# CVE fixes.
ADD --chown=spark \
    https://repo1.maven.org/maven2/org/apache/hive/hive-common/3.1.3/hive-common-3.1.3.jar \
    https://repo1.maven.org/maven2/org/apache/hive/hive-exec/3.1.3/hive-exec-3.1.3-core.jar \
    https://repo1.maven.org/maven2/org/apache/hive/hive-metastore/3.1.3/hive-metastore-3.1.3.jar \
    https://repo1.maven.org/maven2/org/apache/hive/hive-serde/3.1.3/hive-serde-3.1.3.jar \
    https://repo1.maven.org/maven2/org/apache/hive/hive-standalone-metastore/3.1.3/hive-standalone-metastore-3.1.3.jar \
    https://repo1.maven.org/maven2/org/apache/hive/hive-storage-api/2.7.0/hive-storage-api-2.7.0.jar \
    https://repo1.maven.org/maven2/org/apache/hive/shims/hive-shims-common/3.1.3/hive-shims-common-3.1.3.jar \
    https://repo1.maven.org/maven2/org/apache/thrift/libthrift/0.9.3-1/libthrift-0.9.3-1.jar \
    https://repo1.maven.org/maven2/org/apache/thrift/libfb303/0.9.3/libfb303-0.9.3.jar \
    https://repo1.maven.org/maven2/com/google/guava/guava/33.8.0-jre/guava-33.8.0-jre.jar \
    https://repo1.maven.org/maven2/com/google/guava/failureaccess/1.0.3/failureaccess-1.0.3.jar \
    https://repo1.maven.org/maven2/joda-time/joda-time/2.9.9/joda-time-2.9.9.jar \
    https://repo1.maven.org/maven2/org/apache/calcite/calcite-core/1.16.0/calcite-core-1.16.0.jar \
    https://repo1.maven.org/maven2/commons-io/commons-io/2.22.0/commons-io-2.22.0.jar \
    https://repo1.maven.org/maven2/commons-lang/commons-lang/2.6/commons-lang-2.6.jar \
    https://repo1.maven.org/maven2/org/apache/commons/commons-lang3/3.20.0/commons-lang3-3.20.0.jar \
    https://repo1.maven.org/maven2/commons-logging/commons-logging/1.2/commons-logging-1.2.jar \
    https://repo1.maven.org/maven2/javax/servlet/javax.servlet-api/3.1.0/javax.servlet-api-3.1.0.jar \
    ${SPARK_HOME}/hive-3.1.3/

USER root

RUN set -ex; \
    apt-get update; \
    apt-get install -y python3.10-venv; \
    apt-get install -y --only-upgrade openssl libssl3 ca-certificates apt libapt-pkg6.0 \
        libc6 libc-bin libc-dev-bin libc-devtools libc6-dev locales libbrotli1; \
    rm -rf /var/lib/apt/lists/*

USER spark

# Set the working directory
WORKDIR /app

# Delta Lake and S3A jars. hadoop-aws must match the hadoop-client version
# bundled in the base image. The awssdk bundle must be at least the
# aws-java-sdk-v2 version that hadoop-aws declares in hadoop-project's pom
# (2.35.4 for 3.5.0); newer 2.x releases are compatible and carry SDK and
# embedded-netty CVE fixes. 2.54.19 bundles netty 4.1.138.Final, fixing
# CVE-2026-75595 (CRITICAL, netty-handler). analyticsaccelerator-s3 is a
# compile dependency of hadoop-aws (version from hadoop-project's pom) and
# backs S3A's default input stream since 3.5.0.
ADD --chown=spark \
    https://repo1.maven.org/maven2/io/delta/delta-spark_4.2_2.13/4.4.1/delta-spark_4.2_2.13-4.4.1.jar \
    https://repo1.maven.org/maven2/io/delta/delta-storage/4.4.1/delta-storage-4.4.1.jar \
    https://repo1.maven.org/maven2/org/apache/hadoop/hadoop-aws/3.5.0/hadoop-aws-3.5.0.jar \
    https://repo1.maven.org/maven2/software/amazon/s3/analyticsaccelerator/analyticsaccelerator-s3/1.3.1/analyticsaccelerator-s3-1.3.1.jar \
    https://repo1.maven.org/maven2/software/amazon/awssdk/bundle/2.54.19/bundle-2.54.19.jar \
    ${SPARK_HOME}/jars/

# Create venv. The seeded setuptools (ubuntu's 59.6.0) has known CVEs.
RUN python3 -m venv venv && venv/bin/pip install --no-cache --upgrade pip setuptools

# Copy the pyproject.toml so we can install the dependencies first
COPY --chown=spark pyproject.toml /app
RUN venv/bin/python3 -m pip install --no-cache .

# Copy the current directory contents into the container at /app
COPY --chown=spark . /app

# Install the application, then trim the runtime image. The pyspark wheel bundles
# a full duplicate of the Spark jars (runtime uses SPARK_HOME's copy), and pip is
# unused at runtime; its vendored msgpack/setuptools are the only fixable CVEs the
# scanner still flags in our layers. Dropping both keeps the image and scan clean.
RUN venv/bin/python3 -m pip install . \
    && rm -rf venv/lib/python3.10/site-packages/pyspark/jars \
              venv/lib/python3.10/site-packages/pip \
              venv/lib/python3.10/site-packages/pip-*.dist-info \
              venv/bin/pip venv/bin/pip3 venv/bin/pip3.10

USER root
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
USER spark

# Define environment variable
ENV PYTHONUNBUFFERED=1

# Run the worker
CMD ["venv/bin/python3", "-m", "hl7scout.ingesthl7worker"]

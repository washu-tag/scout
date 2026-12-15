# rds-iam-token sidecar (temporal_db_auth=iam). Tokens last 15 minutes; the IRSA webhook
# supplies credentials and AWS_REGION. Flux substitutes the endpoint.
trap 'exit 0' TERM INT
umask 077
while :; do
  if aws rds generate-db-auth-token --hostname '${postgres_host}' --port '${db_port}' \
      --username temporal_iam > /var/run/rds-iam/token.tmp; then
    mv -f /var/run/rds-iam/token.tmp /var/run/rds-iam/token
    sleep 300 & wait
  else
    sleep 10 & wait
  fi
done

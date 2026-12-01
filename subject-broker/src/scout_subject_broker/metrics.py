from prometheus_client import Counter, Histogram

REQUESTS = Counter(
    "scout_subject_broker_requests_total",
    "Subject-label requests by outcome.",
    ["outcome"],
)

LAKE_QUERY_DURATION = Histogram(
    "scout_subject_broker_lake_query_duration_seconds",
    "Time spent in each lake lookup.",
    ["result"],
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0),
)

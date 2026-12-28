# Control run — idempotency disabled

```json
{
  "id": "C1",
  "injected": "Control: the same 3 deliveries with idempotency enforcement switched off",
  "receipts": [
    {
      "http_status": 202,
      "status": "accepted",
      "ticket_id": "WO-EA28391B",
      "delivery_state": "delivered",
      "attempts": 1,
      "replayed": false,
      "note": ""
    },
    {
      "http_status": 202,
      "status": "accepted",
      "ticket_id": "WO-DB412486",
      "delivery_state": "delivered",
      "attempts": 1,
      "replayed": false,
      "note": ""
    },
    {
      "http_status": 202,
      "status": "accepted",
      "ticket_id": "WO-02242043",
      "delivery_state": "delivered",
      "attempts": 1,
      "replayed": false,
      "note": ""
    }
  ],
  "counts": {
    "records_for_key": 3,
    "records_total": 3,
    "outbox_rows": 3,
    "sink_tickets": 3,
    "sink_calls": 3,
    "sink_applies": 3
  },
  "final_state": "3 records, 3 tickets",
  "verdict": "three records and three sink tickets \u2014 the shape of the original bug"
}
```

Three deliveries, three records, three sink tickets. This is the run the S1 test
is written to fail against.

# Checkout is returning 5xx

Alert: `CheckoutHigh5xxRate`, more than 20% of `/checkout` requests failing.
The `checkout` service in this repo is a demo, so the fixes below are demo fixes.

## Impact

Customers can't place orders while the alert is firing.

## Steps

1. Check the current fail rate: `curl -s localhost:8081/metrics | grep checkout_fail_rate`.
2. Find the top error type in Kibana (data view `filebeat-*`, query `service.name : "checkout" and level : "error"`).
3. If the top error is `PaymentGatewayTimeout`, check the payment gateway's status before changing anything in checkout.
4. If the top error is `InventoryUnavailable`, check the inventory service's health and recent deploys.
5. If the top error is `OrdersDbConnectionReset`, check the orders database's connections and restart checkout once it's healthy: `docker compose restart checkout`.
6. Reset the demo fault: `curl -X POST 'localhost:8081/admin/fail-rate?rate=0'`.
7. Confirm the alert resolves in Alertmanager (`localhost:9093`) within about a minute.

## Escalate

If the error rate is still above 20% after 15 minutes, page the checkout owner.

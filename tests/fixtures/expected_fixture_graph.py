"""Expected facts about tests/fixtures/fixture-java-project, asserted by several test layers."""

TOP_LEVEL_TYPES = {
    "com.example.model.Order",
    "com.example.repository.OrderRepository",
    "com.example.repository.InMemoryOrderRepository",
    "com.example.service.PaymentService",
    "com.example.service.FraudService",
    "com.example.service.OrderService",
    "com.example.service.PaymentServiceTest",
    "com.example.controller.OrderController",
    "com.example.report.LegacyReportService",
    "com.example.broken.Broken",
}
FILE_COUNT = 10
CLASS_COUNT = 9
INTERFACE_COUNT = 1

# (caller qualified name, callee qualified name) pairs that MUST be RESOLVED CALLS edges.
EXPECTED_RESOLVED_CALLS = {
    (
        "com.example.service.OrderService.processOrder(Order)",
        "com.example.service.PaymentService.processPayment(Order)",
    ),
    ("com.example.service.OrderService.processOrder(Order)", "com.example.repository.OrderRepository.save(Order)"),
    ("com.example.service.OrderService.processOrder(Order)", "com.example.model.Order.getId()"),
    (
        "com.example.service.OrderService.ordersFor(String)",
        "com.example.repository.OrderRepository.findByCustomer(String)",
    ),
    ("com.example.service.PaymentService.processPayment(Order)", "com.example.service.FraudService.check(Order)"),
    ("com.example.service.PaymentService.processPayment(Order)", "com.example.service.PaymentService.charge(double)"),
    (
        "com.example.service.PaymentService.processPayment(Order,String)",
        "com.example.service.PaymentService.applyCoupon(double,String)",
    ),
    (
        "com.example.controller.OrderController.submit(String,double,String)",
        "com.example.service.OrderService.processOrder(Order)",
    ),
    (
        "com.example.controller.OrderController.submit(String,double,String)",
        "com.example.model.Order.Order(String,double,String)",
    ),
    ("com.example.broken.Broken.ok()", "com.example.broken.Broken.helper()"),
}

# Calls that must NOT become resolved edges (external library / chained receiver).
EXPECTED_NON_RESOLVED_CALL_TEXTS = {
    "store.put(order.getId(), order)",  # Map is external
    'LOGGER.info("processing order " + order.getId())',  # java.util.logging
    "Logger.getLogger(OrderService.class.getName())",
}

EXPECTED_IMPLEMENTS = {
    ("com.example.repository.InMemoryOrderRepository", "com.example.repository.OrderRepository"),
}

EXPECTED_OVERRIDES = {
    (
        "com.example.repository.InMemoryOrderRepository.save(Order)",
        "com.example.repository.OrderRepository.save(Order)",
    ),
    (
        "com.example.repository.InMemoryOrderRepository.findById(String)",
        "com.example.repository.OrderRepository.findById(String)",
    ),
    (
        "com.example.repository.InMemoryOrderRepository.findByCustomer(String)",
        "com.example.repository.OrderRepository.findByCustomer(String)",
    ),
}

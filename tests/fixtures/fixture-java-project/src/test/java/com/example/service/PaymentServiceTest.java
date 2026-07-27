package com.example.service;

import com.example.model.Order;

public class PaymentServiceTest {
    public void processPaymentRejectsFraud() {
        PaymentService service = new PaymentService(new FraudService());
        Order order = new Order("1", 20_000, "c1");
        boolean paid = service.processPayment(order);
        assert !paid;
    }
}

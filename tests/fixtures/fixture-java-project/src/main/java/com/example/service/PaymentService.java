package com.example.service;

import com.example.model.Order;

public class PaymentService {
    private final FraudService fraudService;

    public PaymentService(FraudService fraudService) {
        this.fraudService = fraudService;
    }

    public boolean processPayment(Order order) {
        if (fraudService.check(order)) {
            return false;
        }
        return charge(order.getAmount());
    }

    public boolean processPayment(Order order, String couponCode) {
        double discounted = applyCoupon(order.getAmount(), couponCode);
        return charge(discounted);
    }

    private boolean charge(double amount) {
        return amount > 0;
    }

    private double applyCoupon(double amount, String couponCode) {
        return couponCode == null ? amount : amount * 0.9;
    }
}

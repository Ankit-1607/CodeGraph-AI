package com.example.service;

import com.example.model.Order;

public class FraudService {
    public boolean check(Order order) {
        return order.getAmount() > 10_000;
    }
}

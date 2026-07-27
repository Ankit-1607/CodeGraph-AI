package com.example.model;

public class Order {
    private final String id;
    private final double amount;
    private final String customerId;

    public Order(String id, double amount, String customerId) {
        this.id = id;
        this.amount = amount;
        this.customerId = customerId;
    }

    public String getId() {
        return id;
    }

    public double getAmount() {
        return amount;
    }

    public String getCustomerId() {
        return customerId;
    }
}

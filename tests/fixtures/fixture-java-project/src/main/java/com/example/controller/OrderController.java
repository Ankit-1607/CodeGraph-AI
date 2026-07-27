package com.example.controller;

import com.example.model.Order;
import com.example.service.OrderService;

public class OrderController {
    private final OrderService orderService;

    public OrderController(OrderService orderService) {
        this.orderService = orderService;
    }

    public String submit(String id, double amount, String customerId) {
        Order order = new Order(id, amount, customerId);
        boolean ok = orderService.processOrder(order);
        return ok ? "ACCEPTED" : "REJECTED";
    }
}

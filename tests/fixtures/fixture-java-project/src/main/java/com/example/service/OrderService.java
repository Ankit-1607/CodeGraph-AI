package com.example.service;

import com.example.model.Order;
import com.example.repository.OrderRepository;

import java.util.List;
import java.util.logging.Logger;

public class OrderService {
    private static final Logger LOGGER = Logger.getLogger(OrderService.class.getName());

    private final OrderRepository orderRepository;
    private final PaymentService paymentService;

    public OrderService(OrderRepository orderRepository, PaymentService paymentService) {
        this.orderRepository = orderRepository;
        this.paymentService = paymentService;
    }

    public boolean processOrder(Order order) {
        LOGGER.info("processing order " + order.getId());
        boolean paid = paymentService.processPayment(order);
        if (paid) {
            orderRepository.save(order);
        }
        return paid;
    }

    public List<Order> ordersFor(String customerId) {
        return orderRepository.findByCustomer(customerId);
    }
}

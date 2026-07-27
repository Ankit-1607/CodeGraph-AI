package com.example.repository;

import com.example.model.Order;

import java.util.List;

public interface OrderRepository {
    void save(Order order);

    Order findById(String id);

    List<Order> findByCustomer(String customerId);
}

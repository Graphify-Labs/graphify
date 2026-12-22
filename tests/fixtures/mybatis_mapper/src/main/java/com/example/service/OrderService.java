package com.example.service;

import com.example.mapper.OrderMapper;

public class OrderService {
    private final OrderMapper orderMapper;

    public OrderService(OrderMapper orderMapper) {
        this.orderMapper = orderMapper;
    }

    public String findOrder(long orderId) {
        return orderMapper.selectOrder(orderId);
    }
}

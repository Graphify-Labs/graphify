package com.example.mapper;

public interface OrderMapper {
    String selectOrder(long orderId);

    int insertOrder(String name);
}

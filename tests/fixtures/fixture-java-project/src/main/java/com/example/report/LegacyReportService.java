package com.example.report;

import com.example.model.Order;
import com.example.repository.OrderRepository;

import java.util.List;

public class LegacyReportService {
    private final OrderRepository orderRepository;

    public LegacyReportService(OrderRepository orderRepository) {
        this.orderRepository = orderRepository;
    }

    public String buildReport(String customerId, boolean includeTotals, boolean includeIds, int maxRows,
                              String currency, String separator, boolean verbose) {
        List<Order> orders = orderRepository.findByCustomer(customerId);
        StringBuilder sb = new StringBuilder();
        double total = 0;
        int rows = 0;
        for (Order order : orders) {
            if (rows >= maxRows) {
                break;
            }
            if (includeIds) {
                sb.append(order.getId());
            }
            if (includeTotals) {
                total += order.getAmount();
            }
            if (verbose && order.getAmount() > 100) {
                sb.append(separator).append("large");
            } else if (verbose) {
                sb.append(separator).append("small");
            }
            if (currency != null && !currency.isEmpty()) {
                sb.append(separator).append(currency);
            }
            switch (rows % 3) {
                case 0:
                    sb.append("|");
                    break;
                case 1:
                    sb.append("/");
                    break;
                default:
                    sb.append("-");
            }
            rows++;
            sb.append(includeTotals ? "T" : "F");
            try {
                sb.append(order.getCustomerId().trim());
            } catch (Exception e) {
            }
        }
        if (includeTotals || verbose) {
            sb.append("total=").append(total);
        }
        return sb.toString();
    }
}

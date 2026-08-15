"""
CP-SAT Solver for Assortment Matrix Optimization.

Based on the methodology from "Формирование ассортиментной матрицы склада.docx"

The optimization minimizes the number of SKUs in the assortment matrix
while maintaining a target coverage level of historical demand.
"""
from ortools.sat.python import cp_model
from typing import List, Dict, Tuple
import logging

logger = logging.getLogger(__name__)


def optimize_assortment(
    orders: List[Dict],
    skus: List[Dict],
    target_coverage: float = 0.95,
    optimization_criterion: str = 'orders',
    max_time_seconds: int = 300
) -> Dict:
    """
    Run CP-SAT optimization for assortment matrix.
    
    Args:
        orders: List of order dicts with keys: 'id', 'sku_ids', 'value'
        skus: List of SKU dicts with keys: 'id', 'name'
        target_coverage: Target coverage level (0.0 to 1.0)
        optimization_criterion: 'orders', 'quantity', 'revenue', or 'profit'
        max_time_seconds: Maximum solver time
    
    Returns:
        Dict with keys: 'status', 'selected_skus', 'sku_count', 'coverage', 'fulfilled_orders'
    """
    model = cp_model.CpModel()
    
    # Decision variables: include each SKU in the matrix
    include_sku = {}
    for sku in skus:
        include_sku[sku['id']] = model.NewBoolVar(f"include_sku_{sku['id']}")
    
    # Decision variables: order can be fulfilled
    fulfill_order = {}
    for order in orders:
        fulfill_order[order['id']] = model.NewBoolVar(f"fulfill_order_{order['id']}")
    
    # Constraint: order is fulfilled only if ALL its SKUs are included
    for order in orders:
        for sku_id in order['sku_ids']:
            if sku_id in include_sku:
                # If order is fulfilled, this SKU must be included
                model.AddImplication(fulfill_order[order['id']], include_sku[sku_id])
    
    # Constraint: total demand coverage >= target
    total_value = sum(order['value'] for order in orders)
    if total_value == 0:
        return {'status': 'infeasible', 'reason': 'No demand data'}
    
    min_fulfilled_value = int(target_coverage * total_value)
    model.Add(
        sum(fulfill_order[order['id']] * order['value'] for order in orders) >= min_fulfilled_value
    )
    
    # Objective: minimize number of SKUs
    model.Minimize(sum(include_sku.values()))
    
    # Solve
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max_time_seconds
    solver.parameters.num_workers = 4
    
    status = solver.Solve(model)
    
    # Extract results
    result = {
        'status': 'unknown',
        'selected_skus': [],
        'excluded_skus': [],
        'sku_count': 0,
        'total_sku_count': len(skus),
        'coverage': 0.0,
        'fulfilled_orders': 0,
        'total_orders': len(orders),
        'fulfilled_value': 0,
        'total_value': total_value,
    }
    
    if status == cp_model.OPTIMAL:
        result['status'] = 'optimal'
    elif status == cp_model.FEASIBLE:
        result['status'] = 'feasible'
    elif status == cp_model.INFEASIBLE:
        result['status'] = 'infeasible'
    elif status == cp_model.MODEL_INVALID:
        result['status'] = 'invalid'
    else:
        result['status'] = 'timeout'
    
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        # Extract selected SKUs
        for sku in skus:
            if solver.Value(include_sku[sku['id']]):
                result['selected_skus'].append(sku['id'])
            else:
                result['excluded_skus'].append(sku['id'])
        
        result['sku_count'] = len(result['selected_skus'])
        
        # Calculate actual coverage
        fulfilled_value = sum(
            order['value'] 
            for order in orders 
            if solver.Value(fulfill_order[order['id']])
        )
        result['fulfilled_value'] = fulfilled_value
        result['coverage'] = fulfilled_value / total_value if total_value > 0 else 0
        
        # Count fulfilled orders
        result['fulfilled_orders'] = sum(
            1 for order in orders 
            if solver.Value(fulfill_order[order['id']])
        )
        
        logger.info(
            f"Optimization completed: {result['status']}, "
            f"SKUs: {result['sku_count']}/{result['total_sku_count']}, "
            f"Coverage: {result['coverage']:.2%}"
        )
    
    return result

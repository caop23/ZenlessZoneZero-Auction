"""Integer-certified outer bounds from a linear relaxation of the packing model."""

from dataclasses import dataclass
from time import perf_counter

from ortools.linear_solver import pywraplp
from ortools.sat.python import cp_model


DUAL_PRECISION = 1_000_000


@dataclass
class LinearRow:
    terms: list
    lower: int
    upper: int
    constraint: object


def certificate(coordinates, rows, objective, multipliers):
    """For any dual multipliers, maximize the residual over variable boxes.

    The LP's floating-point solution only chooses the multipliers. Integer
    arithmetic evaluates the actual certificate, including residuals.
    """
    coefficients = [0] * len(coordinates)
    for index, weight in objective.items():
        coefficients[index] = weight * DUAL_PRECISION
    bound = 0
    for row, multiplier in zip(rows, multipliers):
        if multiplier == 0:
            continue
        endpoint = row.upper if multiplier > 0 else row.lower
        if endpoint in {cp_model.INT_MIN, cp_model.INT_MAX}:
            continue
        bound += multiplier * endpoint
        for index, coefficient in row.terms:
            coefficients[index] -= multiplier * coefficient
    for residual, (low, high) in zip(coefficients, coordinates):
        bound += residual * (high if residual >= 0 else low)
    return bound // DUAL_PRECISION


def packing_relaxation(model):
    lp = pywraplp.Solver.CreateSolver("GLOP")
    proto = model.proto
    domains = [list(variable.domain) for variable in proto.variables]
    coordinates = [(domain[0], domain[-1]) for domain in domains]
    assumptions = set(proto.assumptions)
    for literal in assumptions:
        domain = (1, 1) if literal >= 0 else (0, 0)
        coordinates[literal if literal >= 0 else -literal-1] = domain
    variables = [lp.NumVar(low, high, "") for low, high in coordinates]
    rows = []
    for original in proto.constraints:
        if not original.has_linear() or not assumptions.issuperset(original.enforcement_literal):
            continue
        linear = original.linear
        domain = list(linear.domain)
        low, high = domain[0], domain[-1]
        if low == cp_model.INT_MIN and high == cp_model.INT_MAX:
            continue
        terms = list(zip(linear.vars, linear.coeffs))
        constraint = lp.RowConstraint(-lp.infinity() if low == cp_model.INT_MIN else low,
                                      lp.infinity() if high == cp_model.INT_MAX else high, "")
        for index, coefficient in terms:
            constraint.SetCoefficient(variables[index], coefficient)
        rows.append(LinearRow(terms, low, high, constraint))
    return lp, coordinates, variables, rows


def packing_bounds(model, coefficients, ends, seconds):
    if not ends:
        return {}
    start = perf_counter()
    deadline = start + seconds
    lp, coordinates, variables, rows = packing_relaxation(model)
    scale = max(1, max(map(abs, coefficients.values()), default=0))
    objective = lp.Objective()
    objective.SetMaximization()
    results = {}
    for label in ends:
        remaining = deadline - perf_counter()
        if remaining <= 0:
            break
        sign = 1 if label == "upper" else -1
        signed = {index: sign * coefficient for index, coefficient in coefficients.items()}
        for index, coefficient in signed.items():
            objective.SetCoefficient(variables[index], coefficient / scale)
        lp.SetTimeLimit(max(1, round(remaining * 1000)))
        before = perf_counter()
        status = lp.Solve()
        if status != lp.OPTIMAL:
            continue
        multipliers = [round(row.constraint.dual_value() * scale * DUAL_PRECISION) for row in rows]
        results[label] = {"outer": sign * certificate(coordinates, rows, signed, multipliers),
                          "wall_seconds": perf_counter() - before, "rows": len(rows)}
    return results

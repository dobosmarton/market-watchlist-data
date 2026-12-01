import { describe, expect, it } from "vitest";
import type { Financials } from "./schema";
import { earningsSpec, periodsOf, revenueSpec } from "./spec";

const figures = { revenue: 100, op_margin_pct: 12.5, net_income: 9, fcf: 11 };
const ttm = {
  basis: "ttm",
  ttm_figures: ["revenue", "op_income", "net_income", "op_margin_pct", "fcf"],
  ...figures,
  revenue: 105,
};
const data: Financials = {
  slug: "acme",
  ccy: "USD",
  years: [
    { fiscal_year: 2024, ...figures },
    { fiscal_year: 2025, ...figures, fcf: null },
  ],
  latest: ttm,
};

describe("periodsOf", () => {
  it("adds the trailing twelve months after the years", () => {
    expect(periodsOf(data).map((period) => period.label)).toEqual(["2024", "2025", "TTM"]);
  });

  it("leaves out a latest that is just the last year", () => {
    const annual = { ...data, latest: { basis: "annual", ttm_figures: [], ...figures } };
    expect(periodsOf(annual).map((period) => period.label)).toEqual(["2024", "2025"]);
  });

  it("leaves out the TTM figures that are not trailing", () => {
    const revenueOnly = { ...data, latest: { ...ttm, ttm_figures: ["revenue"] } };
    expect(periodsOf(revenueOnly).at(-1)).toEqual({
      label: "TTM",
      revenue: 105,
      op_margin_pct: null,
      net_income: null,
      fcf: null,
    });
  });
});

it("orders the periods on the axis as given", () => {
  const spec = revenueSpec(periodsOf(data), "USD", "#a87829");
  expect(spec).toMatchObject({ encoding: { x: { sort: ["2024", "2025", "TTM"] } } });
});

it("puts net income and FCF side by side, keeping missing values as gaps", () => {
  const spec = earningsSpec(periodsOf(data), "USD");
  expect(spec.data).toMatchObject({
    values: expect.arrayContaining([{ label: "2025", measure: "FCF", value: null }]),
  });
});

"""Map US-GAAP and IFRS tags onto one small set of concepts.

Order matters: the first tag a company reports for a period wins. Extend a list when a
company uses a different tag; ``wl unmapped <slug>`` lists candidates.

ESEF filers often report a line item under their own extension prefix (``APM:``, ``WAL:``)
with a name that many companies share. ``ANY_TAXONOMY`` matches such a tag under any prefix.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

type Kind = Literal["flow", "instant", "cover"]

ANY_TAXONOMY = "*"
# Figures typed in from annual reports (sources/manual.py): tag = concept name, lowest priority.
MANUAL_TAXONOMY = "manual"


class Concept(StrEnum):
    REVENUE = "revenue"
    GROSS_PROFIT = "gross_profit"
    COST_OF_REVENUE = "cost_of_revenue"
    OPERATING_INCOME = "op_income"
    NET_INCOME = "net_income"
    INTEREST_EXPENSE = "interest_expense"
    OPERATING_CASH_FLOW = "cfo"
    SHARE_BASED_PAY = "share_based_pay"
    CAPEX = "capex"
    DEPRECIATION = "dna"
    DEPRECIATION_PPE = "dep_ppe"
    DEPRECIATION_ROU = "dep_rou"
    AMORTISATION = "amort"
    DEPRECIATION_AND_IMPAIRMENT = "dna_impairment"
    IMPAIRMENT_NET = "impairment_net"
    IMPAIRMENT = "impairment"
    IMPAIRMENT_INTANGIBLE = "impairment_intangible"
    IMPAIRMENT_TANGIBLE = "impairment_tangible"
    ONE_OFF_GAINS = "one_off_gains"
    CASH = "cash"
    SHORT_TERM_INVESTMENTS = "short_term_investments"
    CASH_AND_SHORT_TERM_INVESTMENTS = "cash_and_short_term_investments"
    DEBT_TOTAL = "debt_total"
    DEBT_LONG_TERM = "debt_long_term"
    DEBT_NONCURRENT = "debt_noncurrent"
    DEBT_CURRENT_TOTAL = "debt_current_total"
    DEBT_CURRENT = "debt_current"
    SHORT_TERM_BORROWINGS = "short_term_borrowings"
    EQUITY = "equity"
    TOTAL_ASSETS = "total_assets"
    SHARES_DILUTED = "shares_diluted"
    SHARES_BASIC = "shares_basic"
    SHARES_OUTSTANDING = "shares_outstanding"
    EPS_DILUTED = "eps_diluted"


# Balance-sheet values at the fiscal year end. Everything else but the cover-page counts
# (COVER), including the weighted average share count, is a flow reported over the fiscal year.
INSTANTS = frozenset(
    {
        Concept.CASH,
        Concept.SHORT_TERM_INVESTMENTS,
        Concept.CASH_AND_SHORT_TERM_INVESTMENTS,
        Concept.DEBT_TOTAL,
        Concept.DEBT_LONG_TERM,
        Concept.DEBT_NONCURRENT,
        Concept.DEBT_CURRENT_TOTAL,
        Concept.DEBT_CURRENT,
        Concept.SHORT_TERM_BORROWINGS,
        Concept.EQUITY,
        Concept.TOTAL_ASSETS,
    }
)

# Counts dated by a filing's cover page, not by a period: no year, quarter or balance sheet
# reads them, only the share count a market cap uses (marts.fin_ttm).
COVER = frozenset({Concept.SHARES_OUTSTANDING})


# Concepts whose tags are totals and parts of one another, filed side by side: the largest
# value wins (all their tags share one priority), so a zero line or a part never hides a total.
LARGEST_WINS = frozenset(
    {
        Concept.IMPAIRMENT,
        Concept.IMPAIRMENT_INTANGIBLE,
        Concept.IMPAIRMENT_TANGIBLE,
        Concept.SHORT_TERM_INVESTMENTS,
        Concept.COST_OF_REVENUE,
    }
)


def kind(concept: Concept) -> Kind:
    if concept in COVER:
        return "cover"
    return "instant" if concept in INSTANTS else "flow"


TAGS: dict[Concept, list[tuple[str, str]]] = {
    Concept.REVENUE: [
        ("us-gaap", "Revenues"),
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        # the gross figure, for filers that tag only it; the net one above wins where both are
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
        ("us-gaap", "SalesRevenueNet"),
        ("ifrs-full", "Revenue"),
        ("ifrs-full", "RevenueFromContractsWithCustomers"),
    ],
    # Revenue less the cost of revenue; fin_annual works it out from COST_OF_REVENUE for a filer
    # that tags no gross profit line.
    Concept.GROSS_PROFIT: [("us-gaap", "GrossProfit"), ("ifrs-full", "GrossProfit")],
    Concept.COST_OF_REVENUE: [
        ("us-gaap", "CostOfRevenue"),
        ("us-gaap", "CostOfGoodsAndServicesSold"),
        ("ifrs-full", "CostOfSales"),
    ],
    Concept.OPERATING_INCOME: [
        ("us-gaap", "OperatingIncomeLoss"),
        ("ifrs-full", "ProfitLossFromOperatingActivities"),
    ],
    Concept.NET_INCOME: [
        ("us-gaap", "NetIncomeLoss"),
        ("us-gaap", "NetIncomeLossAvailableToCommonStockholdersBasic"),
        ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"),
        ("ifrs-full", "ProfitLoss"),
    ],
    # The interest on borrowings that operating profit has to cover: the non-operating line
    # first where a filer splits it out; under IFRS the finance costs, lease interest included.
    Concept.INTEREST_EXPENSE: [
        ("us-gaap", "InterestExpenseNonoperating"),
        ("us-gaap", "InterestExpense"),
        ("us-gaap", "InterestExpenseDebt"),
        ("us-gaap", "InterestAndDebtExpense"),
        ("ifrs-full", "FinanceCosts"),
        ("ifrs-full", "InterestExpense"),
    ],
    Concept.OPERATING_CASH_FLOW: [
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities"),
    ],
    # The non-cash charge the cash flow statement adds back, so free cash flow can be taken
    # after it; the expense from the notes where the add-back is not tagged.
    Concept.SHARE_BASED_PAY: [
        ("us-gaap", "ShareBasedCompensation"),
        ("us-gaap", "AllocatedShareBasedCompensationExpense"),
        ("ifrs-full", "AdjustmentsForSharebasedPayments"),
        ("ifrs-full", "ExpenseFromSharebasedPaymentTransactionsWithEmployees"),
    ],
    Concept.CAPEX: [
        ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
        ("us-gaap", "PaymentsToAcquireProductiveAssets"),
        ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
        ("ifrs-full", "PurchaseOfPropertyPlantAndEquipment"),
        (
            "ifrs-full",
            "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets",
        ),
        (
            ANY_TAXONOMY,
            "PurchaseOfPropertyPlantAndEquipmentAndPurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
        ),
    ],
    Concept.DEPRECIATION: [
        ("us-gaap", "DepreciationDepletionAndAmortization"),
        ("us-gaap", "DepreciationAndAmortization"),
        ("us-gaap", "DepreciationAmortizationAndAccretionNet"),
        ("ifrs-full", "DepreciationAndAmortisationExpense"),
        ("ifrs-full", "AdjustmentsForDepreciationAndAmortisationExpense"),
    ],
    # D&A with write-downs in one line; fin_annual uses it as D&A only when nothing else is
    # tagged, and in EBITDA instead of D&A plus the write-downs below.
    Concept.DEPRECIATION_AND_IMPAIRMENT: [
        (
            "ifrs-full",
            "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
        ),
        (
            "ifrs-full",
            "AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
        ),
    ],
    # Write-downs added back into EBITDA, as the peers' EBITDA typed from their reports has
    # them (`reported:` in industries.example/).
    # Never the non-operating ones: impairments of investments and equity-method stakes, tax
    # effects, credit losses (IFRS 9), inventory write-downs, restructuring-and-impairment mixes.
    # Net of reversals, signed (a charge positive): it beats the gross lines below.
    Concept.IMPAIRMENT_NET: [
        ("ifrs-full", "ImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss"),
        (
            "ifrs-full",
            "AdjustmentsForImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
        ),
    ],
    # Aggregates of every write-down (largest wins)
    Concept.IMPAIRMENT: [
        ("us-gaap", "OtherAssetImpairmentCharges"),
        ("us-gaap", "AssetImpairmentCharges"),
        ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLoss"),
    ],
    # Goodwill and other intangible assets (largest wins); added to the tangible class when
    # no aggregate is larger
    Concept.IMPAIRMENT_INTANGIBLE: [
        ("us-gaap", "GoodwillAndIntangibleAssetImpairment"),
        ("us-gaap", "GoodwillImpairmentLoss"),
        ("us-gaap", "ImpairmentOfIntangibleAssetsExcludingGoodwill"),
        ("us-gaap", "ImpairmentOfIntangibleAssetsFinitelived"),
        ("us-gaap", "ImpairmentOfIntangibleAssetsIndefinitelivedExcludingGoodwill"),
        ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLossGoodwill"),
        ("ifrs-full", "AdjustmentsForImpairmentLossRecognisedInProfitOrLossGoodwill"),
        ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLossIntangibleAssetsOtherThanGoodwill"),
    ],
    # Property, plant and equipment, right-of-use and other long-lived assets (largest wins)
    Concept.IMPAIRMENT_TANGIBLE: [
        ("us-gaap", "ImpairmentOfLongLivedAssetsHeldForUse"),
        ("us-gaap", "ImpairmentOfLongLivedAssetsToBeDisposedOf"),
        ("us-gaap", "TangibleAssetImpairmentCharges"),
        ("us-gaap", "OperatingLeaseImpairmentLoss"),
        (
            "ifrs-full",
            "ImpairmentLossRecognisedInProfitOrLossPropertyPlantAndEquipmentIncludingRightofuseAssets",
        ),
        ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLossPropertyPlantAndEquipment"),
        ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLossRightofuseAssets"),
    ],
    # Parts of D&A for filers that tag no total; fin_annual and fin_ttm sum them only then.
    Concept.DEPRECIATION_PPE: [
        ("us-gaap", "Depreciation"),
        ("ifrs-full", "DepreciationPropertyPlantAndEquipment"),
    ],
    Concept.DEPRECIATION_ROU: [("ifrs-full", "DepreciationRightofuseAssets")],
    Concept.AMORTISATION: [
        ("us-gaap", "AmortizationOfIntangibleAssets"),
        ("ifrs-full", "AmortisationExpense"),
        ("ifrs-full", "AmortisationIntangibleAssetsOtherThanGoodwill"),
    ],
    Concept.CASH: [
        ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
        ("us-gaap", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
        ("ifrs-full", "CashAndCashEquivalents"),
        ("us-gaap", "Cash"),  # for filers that tag only this; a part of the lines above otherwise
    ],
    # Deposits and securities held as cash outside cash and equivalents, current only; never
    # equity stakes, long-term investments or catch-all financial-asset lines. Net debt takes
    # them off as it does cash. An IFRS filer may hold its securities only in the current
    # financial assets at fair value through profit or loss (tagging current investments 0);
    # derivative assets have their own line, so that line is its securities. Banks hold
    # trading assets there, but they are valued on P/E, which takes no cash off.
    Concept.SHORT_TERM_INVESTMENTS: [
        ("us-gaap", "ShortTermInvestments"),
        ("us-gaap", "MarketableSecuritiesCurrent"),
        ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
        ("us-gaap", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent"),
        ("ifrs-full", "CurrentInvestments"),
        ("ifrs-full", "ShorttermDepositsNotClassifiedAsCashEquivalents"),
        ("ifrs-full", "CurrentFinancialAssetsAtFairValueThroughProfitOrLoss"),
    ],
    # cash and short-term investments in one line: less cash, they are the short-term
    # investments of a filer that tags no line of its own for them
    Concept.CASH_AND_SHORT_TERM_INVESTMENTS: [
        ("us-gaap", "CashCashEquivalentsAndShortTermInvestments"),
    ],
    # Debt comes in levels; marts.balance_sheet counts each borrowing once:
    # all borrowings (an IFRS total), or long-term debt with its current portion (a US total)
    # plus short-term borrowings, or the non-current part plus the current part.
    Concept.DEBT_TOTAL: [("ifrs-full", "Borrowings")],
    Concept.DEBT_LONG_TERM: [
        ("us-gaap", "LongTermDebt"),
        ("us-gaap", "DebtInstrumentCarryingAmount"),
    ],
    Concept.DEBT_NONCURRENT: [
        ("us-gaap", "LongTermDebtNoncurrent"),
        ("us-gaap", "ConvertibleNotesPayableNoncurrent"),
        ("us-gaap", "ConvertibleDebtNoncurrent"),
        ("ifrs-full", "NoncurrentPortionOfNoncurrentBorrowings"),
        ("ifrs-full", "LongtermBorrowings"),
        ("us-gaap", "LongTermNotesPayable"),
        # debt with finance leases, for filers that tag nothing narrower
        ("us-gaap", "LongTermDebtAndCapitalLeaseObligations"),
    ],
    # all current borrowings, short-term ones included
    Concept.DEBT_CURRENT_TOTAL: [
        ("us-gaap", "DebtCurrent"),
        ("ifrs-full", "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"),
    ],
    # the current portion of long-term debt only
    Concept.DEBT_CURRENT: [
        ("us-gaap", "LongTermDebtCurrent"),
        ("us-gaap", "ConvertibleDebtCurrent"),
        ("ifrs-full", "CurrentPortionOfLongtermBorrowings"),
        ("us-gaap", "LongTermDebtAndCapitalLeaseObligationsCurrent"),  # as the noncurrent one
    ],
    Concept.SHORT_TERM_BORROWINGS: [
        ("us-gaap", "ShortTermBorrowings"),
        ("ifrs-full", "ShorttermBorrowings"),
    ],
    # Typed only (`adjustments:` in financials/<slug>.yaml): gains (+) or losses (-) inside
    # operating profit from disposals or remeasurements of businesses or non-current assets,
    # and bargain purchases; never restructuring or litigation. EBITDA leaves them out.
    Concept.ONE_OFF_GAINS: [],
    # Total equity, non-controlling interests included: the capital beside net debt that the
    # consolidated operating profit earns on. The owners' share where no total is tagged.
    Concept.EQUITY: [
        ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        ("us-gaap", "StockholdersEquity"),
        ("ifrs-full", "Equity"),
        ("ifrs-full", "EquityAttributableToOwnersOfParent"),
    ],
    Concept.TOTAL_ASSETS: [("us-gaap", "Assets"), ("ifrs-full", "Assets")],
    Concept.SHARES_DILUTED: [
        ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
        ("ifrs-full", "AdjustedWeightedAverageShares"),
        ("ifrs-full", "WeightedAverageShares"),
    ],
    # The weighted basic count, which a market cap counts (marts.fin_ttm): it holds pre-funded
    # warrants, and never the shares of convertible notes that the diluted count can add.
    Concept.SHARES_BASIC: [
        ("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic"),
        ("us-gaap", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
        ("ifrs-full", "WeightedAverageShares"),
    ],
    # The count of shares outstanding on a filing's cover page, dated by that page: newer than
    # any period's average, so it shows the shares issued since.
    Concept.SHARES_OUTSTANDING: [("dei", "EntityCommonStockSharesOutstanding")],
    # Most ESEF filers tag EPS but not the share count; fin_annual derives shares from it.
    Concept.EPS_DILUTED: [
        ("us-gaap", "EarningsPerShareDiluted"),
        ("ifrs-full", "DilutedEarningsLossPerShare"),
    ],
}


def concept_rows() -> list[tuple[str, str, str, int, str]]:
    """(concept, taxonomy, tag, priority, kind) rows for the ``concept_map`` table.

    A tag's priority is its place in the list, typed figures last; the tags of a
    ``LARGEST_WINS`` concept share priority 0, so the marts pick the largest of them.
    """
    return [
        (concept.value, taxonomy, tag, _priority(concept, place, taxonomy), kind(concept))
        for concept, tags in TAGS.items()
        for place, (taxonomy, tag) in enumerate([*tags, (MANUAL_TAXONOMY, concept.value)])
    ]


def _priority(concept: Concept, place: int, taxonomy: str) -> int:
    largest_wins = concept in LARGEST_WINS and taxonomy != MANUAL_TAXONOMY
    return 0 if largest_wins else place

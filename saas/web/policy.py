"""The billing rules every page states, in one set of words (owner, 2026-12-01), so the home page, /pricing, the
content pages, the legal pages and the app's billing page can never word them differently. Templates read them as
`policy` (routes.common_context); content.py's comparison rows and answers import them.

What the code does, which the words describe: a job holds its credits when it starts (billing/ledger.hold); a job
that ends without Shorts, failed or cancelled, gets the whole hold back (ledger.release); a job that makes Shorts
takes the larger of the video's minutes and three times the Shorts' minutes, never more than it held (ledger.settle).
Money is never refunded. Prices are set without tax: GST in India, whatever applies elsewhere.
"""
from types import SimpleNamespace

GST = "Prices exclude GST."
GST_HI = "कीमतों में GST शामिल नहीं है।"
# The same line on a page priced in dollars (every country but India): tax is added at checkout.
TAX_GLOBAL = "Prices exclude tax."
TAX_GLOBAL_HI = "कीमतों में टैक्स शामिल नहीं है।"
TAX = "Prices don’t include GST or other taxes, which are added where they apply."
NO_REFUNDS = "Purchases are final and never refunded."
FAILED_JOB = "A failed or cancelled job uses no credits."


def for_currency(currency: str) -> SimpleNamespace:
    """The words for a page priced in `currency`: GST where it is rupees, plain tax everywhere else."""
    india = (currency or "").upper() == "INR"
    return SimpleNamespace(GST=GST if india else TAX_GLOBAL, GST_HI=GST_HI if india else TAX_GLOBAL_HI, TAX=TAX,
                           NO_REFUNDS=NO_REFUNDS, FAILED_JOB=FAILED_JOB)
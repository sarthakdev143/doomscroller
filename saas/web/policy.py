"""The billing rules every page states, in one set of words (owner, 2026-12-01), so the home page, /pricing, the
content pages, the legal pages and the app's billing page can never word them differently. Templates read them as
`policy` (routes.common_context); content.py's comparison rows and answers import them.

What the code does, which the words describe: a job holds its credits when it starts (billing/ledger.hold); a job
that ends without Shorts, failed or cancelled, gets the whole hold back (ledger.release); a job that makes Shorts
takes the larger of the video's minutes and three times the Shorts' minutes, never more than it held (ledger.settle).
Money is never refunded. Prices are set without GST.
"""

GST = "Prices exclude GST."
GST_HI = "कीमतों में GST शामिल नहीं है।"
TAX = "Prices don’t include GST or other taxes, which are added where they apply."
NO_REFUNDS = "Purchases are final and never refunded."
FAILED_JOB = "A failed or cancelled job uses no credits."
AUTOPILOT_PLAN = "autopilot"


def on_sale(slug: object) -> bool:
    """Whether a plan is on sale: listed on the marketing pages (home, /pricing, the content pages) and in the app's
    billing catalog, and open to checkout. Every plan, except the Autopilot plan until SAAS_AUTOPILOT_ON_SALE says
    its payment link is mapped."""
    from ..config import settings

    return slug != AUTOPILOT_PLAN or settings.autopilot_on_sale

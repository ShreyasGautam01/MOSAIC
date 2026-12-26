"""Source-grounded semantic evaluation and benchmark tooling.

Evaluation data is local and private by default. Public fixtures must be synthetic.
"""

from mosaic.evaluation.contracts import EvaluationDataset

__all__ = ["EvaluationDataset"]

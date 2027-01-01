"""A small reverse-mode autograd engine over NumPy arrays.

This exists because the build environment has NumPy but no PyTorch, and
installing a multi-hundred-megabyte torch wheel into a memory-constrained
VM was not a sensible risk.  It implements exactly the operations the
transformer needs, with real gradients (verified by finite-difference
tests), not a simulation of training.

It is deliberately not a general deep-learning framework.  The honest
scaling path is to port ``model.py`` to PyTorch/JAX for GPU training; the
architecture, tokenizer, data format, and checkpoint metadata carry over,
the tensor backend does not.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Callable, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

_state = threading.local()


def _grad_enabled() -> bool:
    return getattr(_state, "enabled", True)


@contextlib.contextmanager
def no_grad():
    """Disable graph construction (inference and evaluation)."""
    previous = _grad_enabled()
    _state.enabled = False
    try:
        yield
    finally:
        _state.enabled = previous


def _unbroadcast(grad: np.ndarray, shape: Tuple[int, ...]) -> np.ndarray:
    """Sum ``grad`` back down to ``shape`` after NumPy broadcasting."""
    while grad.ndim > len(shape):
        grad = grad.sum(axis=0)
    for axis, dim in enumerate(shape):
        if dim == 1 and grad.shape[axis] != 1:
            grad = grad.sum(axis=axis, keepdims=True)
    return grad.reshape(shape)


Parent = Tuple["Tensor", Callable[[np.ndarray], np.ndarray]]


class Tensor:
    __slots__ = ("data", "grad", "requires_grad", "_parents", "name")

    def __init__(
        self,
        data: Union[np.ndarray, float, int, list],
        requires_grad: bool = False,
        parents: Optional[List[Parent]] = None,
        name: str = "",
    ) -> None:
        if not isinstance(data, np.ndarray):
            # Preserve NumPy scalar dtypes (a float64 reduction must not be
            # silently rounded to float32); plain Python values are float32.
            data = np.asarray(data) if isinstance(data, np.generic) else np.asarray(data, dtype=np.float32)
        self.data = data
        self.requires_grad = bool(requires_grad)
        self.grad: Optional[np.ndarray] = None
        self._parents = parents or []
        self.name = name

    # -- basics ---------------------------------------------------------
    @property
    def shape(self) -> Tuple[int, ...]:
        return self.data.shape

    @property
    def ndim(self) -> int:
        return self.data.ndim

    @property
    def dtype(self):
        return self.data.dtype

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Tensor(shape={self.shape}, requires_grad={self.requires_grad})"

    @staticmethod
    def _wrap(data: np.ndarray, parents: List[Parent]) -> "Tensor":
        if not _grad_enabled():
            return Tensor(data, requires_grad=False)
        live = [(p, fn) for p, fn in parents if p.requires_grad]
        return Tensor(data, requires_grad=bool(live), parents=live)

    @staticmethod
    def _coerce(other: Union["Tensor", np.ndarray, float, int]) -> "Tensor":
        if isinstance(other, Tensor):
            return other
        return Tensor(np.asarray(other))

    def zero_grad(self) -> None:
        self.grad = None

    def backward(self, grad: Optional[np.ndarray] = None) -> None:
        if grad is None:
            if self.data.size != 1:
                raise ValueError("backward() without grad requires a scalar")
            grad = np.ones_like(self.data)
        # Iterative topological sort: transformer graphs are deep enough
        # that recursion is a needless risk.
        topo: List[Tensor] = []
        seen = set()
        stack: List[Tuple[Tensor, bool]] = [(self, False)]
        while stack:
            node, expanded = stack.pop()
            if expanded:
                topo.append(node)
                continue
            if id(node) in seen:
                continue
            seen.add(id(node))
            stack.append((node, True))
            for parent, _ in node._parents:
                if id(parent) not in seen:
                    stack.append((parent, False))
        grads = {id(self): np.asarray(grad, dtype=self.data.dtype)}
        for node in reversed(topo):
            node_grad = grads.get(id(node))
            if node_grad is None:
                continue
            if node.requires_grad and not node._parents:
                node.grad = node_grad if node.grad is None else node.grad + node_grad
            for parent, fn in node._parents:
                contribution = np.asarray(fn(node_grad), dtype=parent.data.dtype)
                if contribution.shape != parent.shape:
                    contribution = _unbroadcast(contribution, parent.shape)
                existing = grads.get(id(parent))
                grads[id(parent)] = contribution if existing is None else existing + contribution

    # -- elementwise ----------------------------------------------------
    def __add__(self, other) -> "Tensor":
        other = self._coerce(other)
        return self._wrap(
            self.data + other.data,
            [
                (self, lambda g: _unbroadcast(g, self.shape)),
                (other, lambda g: _unbroadcast(g, other.shape)),
            ],
        )

    __radd__ = __add__

    def __neg__(self) -> "Tensor":
        return self._wrap(-self.data, [(self, lambda g: -g)])

    def __sub__(self, other) -> "Tensor":
        return self + (-self._coerce(other))

    def __rsub__(self, other) -> "Tensor":
        return self._coerce(other) + (-self)

    def __mul__(self, other) -> "Tensor":
        other = self._coerce(other)
        return self._wrap(
            self.data * other.data,
            [
                (self, lambda g: _unbroadcast(g * other.data, self.shape)),
                (other, lambda g: _unbroadcast(g * self.data, other.shape)),
            ],
        )

    __rmul__ = __mul__

    def __truediv__(self, other) -> "Tensor":
        other = self._coerce(other)
        return self * (other ** -1.0)

    def __rtruediv__(self, other) -> "Tensor":
        return self._coerce(other) * (self ** -1.0)

    def __pow__(self, power: float) -> "Tensor":
        if not isinstance(power, (int, float)):
            raise TypeError("Tensor ** supports scalar powers only")
        return self._wrap(
            self.data ** power,
            [(self, lambda g: g * (power * self.data ** (power - 1.0)))],
        )

    def sigmoid(self) -> "Tensor":
        # Stable formulation for large negative inputs.
        x = self.data
        out = np.empty_like(x, dtype=np.result_type(x, np.float32))
        positive = x >= 0
        out[positive] = 1.0 / (1.0 + np.exp(-x[positive]))
        exp_x = np.exp(x[~positive])
        out[~positive] = exp_x / (1.0 + exp_x)
        return self._wrap(out, [(self, lambda g: g * out * (1.0 - out))])

    def silu(self) -> "Tensor":
        return self * self.sigmoid()

    def exp(self) -> "Tensor":
        out = np.exp(self.data)
        return self._wrap(out, [(self, lambda g: g * out)])

    def log(self) -> "Tensor":
        return self._wrap(np.log(self.data), [(self, lambda g: g / self.data)])

    def rsqrt(self) -> "Tensor":
        out = 1.0 / np.sqrt(self.data)
        return self._wrap(out, [(self, lambda g: g * (-0.5 * out ** 3))])

    def softmax(self, axis: int = -1) -> "Tensor":
        shifted = self.data - self.data.max(axis=axis, keepdims=True)
        exp = np.exp(shifted)
        out = exp / exp.sum(axis=axis, keepdims=True)

        def backward(g: np.ndarray) -> np.ndarray:
            return out * (g - (g * out).sum(axis=axis, keepdims=True))

        return self._wrap(out, [(self, backward)])

    # -- reductions and shape ------------------------------------------
    def sum(self, axis=None, keepdims: bool = False) -> "Tensor":
        out = self.data.sum(axis=axis, keepdims=keepdims)

        def backward(g: np.ndarray) -> np.ndarray:
            if axis is not None and not keepdims:
                axes = (axis,) if isinstance(axis, int) else tuple(axis)
                axes = tuple(a % self.ndim for a in axes)
                shape = list(self.shape)
                for a in axes:
                    shape[a] = 1
                g = g.reshape(shape)
            return np.broadcast_to(g, self.shape).copy()

        return self._wrap(out, [(self, backward)])

    def mean(self, axis=None, keepdims: bool = False) -> "Tensor":
        if axis is None:
            count = self.data.size
        else:
            axes = (axis,) if isinstance(axis, int) else tuple(axis)
            count = 1
            for a in axes:
                count *= self.shape[a]
        return self.sum(axis=axis, keepdims=keepdims) * (1.0 / count)

    def reshape(self, *shape: int) -> "Tensor":
        if len(shape) == 1 and isinstance(shape[0], (tuple, list)):
            shape = tuple(shape[0])
        out = self.data.reshape(shape)
        return self._wrap(out, [(self, lambda g: g.reshape(self.shape))])

    def transpose(self, *axes: int) -> "Tensor":
        if len(axes) == 1 and isinstance(axes[0], (tuple, list)):
            axes = tuple(axes[0])
        if not axes:
            axes = tuple(reversed(range(self.ndim)))
        axes = tuple(a % self.ndim for a in axes)
        inverse = tuple(np.argsort(axes))
        return self._wrap(
            np.transpose(self.data, axes),
            [(self, lambda g: np.transpose(g, inverse))],
        )

    @property
    def T(self) -> "Tensor":
        return self.transpose()

    def slice(self, key) -> "Tensor":
        out = self.data[key]

        def backward(g: np.ndarray) -> np.ndarray:
            grad = np.zeros_like(self.data)
            grad[key] = grad[key] + g
            return grad

        return self._wrap(out, [(self, backward)])

    def __getitem__(self, key) -> "Tensor":
        return self.slice(key)

    # -- linear algebra -------------------------------------------------
    def __matmul__(self, other: "Tensor") -> "Tensor":
        other = self._coerce(other)
        if self.ndim < 2 or other.ndim < 2:
            raise ValueError("matmul requires at least 2D operands")
        out = np.matmul(self.data, other.data)
        return self._wrap(
            out,
            [
                (self, lambda g: _unbroadcast(np.matmul(g, np.swapaxes(other.data, -1, -2)), self.shape)),
                (other, lambda g: _unbroadcast(np.matmul(np.swapaxes(self.data, -1, -2), g), other.shape)),
            ],
        )

    def embedding(self, indices: np.ndarray) -> "Tensor":
        indices = np.asarray(indices)
        out = self.data[indices]

        def backward(g: np.ndarray) -> np.ndarray:
            grad = np.zeros_like(self.data)
            np.add.at(grad, indices, g)
            return grad

        return self._wrap(out, [(self, backward)])


def concat(tensors: Sequence[Tensor], axis: int = -1) -> Tensor:
    tensors = list(tensors)
    axis = axis % tensors[0].ndim
    sizes = [t.shape[axis] for t in tensors]
    out = np.concatenate([t.data for t in tensors], axis=axis)
    parents: List[Parent] = []
    start = 0
    for tensor, size in zip(tensors, sizes):
        lo, hi = start, start + size

        def make_backward(lo=lo, hi=hi):
            def backward(g: np.ndarray) -> np.ndarray:
                key = [slice(None)] * g.ndim
                key[axis] = slice(lo, hi)
                return g[tuple(key)]

            return backward

        parents.append((tensor, make_backward()))
        start = hi
    return Tensor._wrap(out, parents)


def cross_entropy(
    logits: Tensor, targets: np.ndarray, weights: Optional[np.ndarray] = None
) -> Tensor:
    """Mean weighted cross-entropy over the last axis.

    ``weights`` has the shape of ``targets``; zero-weighted positions
    (prompt tokens and padding in SFT) contribute neither loss nor grad.
    """
    targets = np.asarray(targets)
    if weights is None:
        weights = np.ones(targets.shape, dtype=np.float32)
    weights = np.asarray(weights, dtype=np.float64)
    total = float(weights.sum())
    if total <= 0:
        raise ValueError("cross_entropy needs at least one weighted position")
    x = logits.data.astype(np.float64)
    shifted = x - x.max(axis=-1, keepdims=True)
    log_probs = shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))
    picked = np.take_along_axis(log_probs, targets[..., None], axis=-1)[..., 0]
    loss = np.asarray(-(picked * weights).sum() / total, dtype=np.float64)

    def backward(g: np.ndarray) -> np.ndarray:
        probs = np.exp(log_probs)
        np.put_along_axis(
            probs,
            targets[..., None],
            np.take_along_axis(probs, targets[..., None], axis=-1) - 1.0,
            axis=-1,
        )
        return (probs * (weights[..., None] / total) * float(g)).astype(logits.data.dtype)

    return Tensor._wrap(loss, [(logits, backward)])


def parameters_of(tensors: Iterable[Tensor]) -> List[Tensor]:
    return [t for t in tensors if t.requires_grad]

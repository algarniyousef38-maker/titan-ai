from dataclasses import dataclass, field

@dataclass
class PurgedKFold:
    n_splits: int = 5
    purge_gap: int = 5

    def split(self, n):
        if self.n_splits < 2 or self.purge_gap < 0 or n < self.n_splits:
            raise ValueError('Invalid split configuration')
        for k in range(self.n_splits):
            start = k*n//self.n_splits
            end = (k+1)*n//self.n_splits
            train = list(range(max(0,start-self.purge_gap)))
            test = list(range(start,end))
            if train and test:
                yield train,test

@dataclass
class HoldoutVault:
    consumed: bool = False
    consumed_by: list = field(default_factory=list)

    def try_access(self, requester):
        if self.consumed:
            raise RuntimeError('Holdout already consumed')
        self.consumed = True
        self.consumed_by.append(requester)
        return True

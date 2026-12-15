// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

/// The standard Rust chain does not implement ExactSizeIterator, and we need
/// to keep track of size so we can intersperse.
pub(crate) struct SizedChain<I, I2> {
    one: I,
    two: I2,
}

impl<I, I2> SizedChain<I, I2>
where
    I: ExactSizeIterator,
    I2: ExactSizeIterator<Item = I::Item>,
{
    pub fn new(one: I, two: I2) -> Self {
        SizedChain { one, two }
    }
}

impl<I, I2> Iterator for SizedChain<I, I2>
where
    I: ExactSizeIterator,
    I2: ExactSizeIterator<Item = I::Item>,
{
    type Item = I::Item;

    fn next(&mut self) -> Option<Self::Item> {
        if self.one.len() > 0 {
            self.one.next()
        } else if self.two.len() > 0 {
            self.two.next()
        } else {
            None
        }
    }

    fn size_hint(&self) -> (usize, Option<usize>) {
        let remaining = self.one.len() + self.two.len();
        (remaining, Some(remaining))
    }
}

impl<I, I2> ExactSizeIterator for SizedChain<I, I2>
where
    I: ExactSizeIterator,
    I2: ExactSizeIterator<Item = I::Item>,
{
}

#[cfg(test)]
mod test {
    use super::SizedChain;

    fn chain(a: &[u32], b: &[u32]) -> Vec<u32> {
        SizedChain::new(a.iter().cloned(), b.iter().cloned()).collect()
    }

    #[test]
    fn sized_chain() {
        let a = &[1, 2, 3];
        let b = &[11, 22, 33];
        assert_eq!(&chain(a, b), &[1, 2, 3, 11, 22, 33]);
    }
}

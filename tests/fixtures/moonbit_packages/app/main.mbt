fn run() -> Int { @math.read() }
fn make() -> @math.Box { @math.Box::zero() }
fn read() -> Int { 0 }
fn unrelated() -> Int { @missing.read() }

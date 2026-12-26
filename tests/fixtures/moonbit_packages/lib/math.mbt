pub struct Box { value : Int }
pub trait Value { get(Self) -> Int }
pub impl Value for Box with get(self) { self.value }
pub fn Box::zero() -> Box { { value: 0 } }
pub fn read() -> Int { 42 }
pub const Limit : Int = 10
let answer = 42
pub enum Choice { Yes; No }
pub type Id
test "one" { ignore(read()) }
pub typealias Score = Int
pub typealias @pkg.Tag

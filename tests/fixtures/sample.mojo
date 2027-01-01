from collections import List

struct Point(Copyable, Movable):
    var x: Int
    var y: Int

    def __init__(out self, x: Int, y: Int):
        self.x = x
        self.y = y

    def dist_sq(self) -> Int:
        return self.x * self.x + self.y * self.y

trait Drawable:
    def draw(self): ...

def origin() -> Point:
    return Point(0, 0)

def add(a: Int, b: Int) -> Int:
    return a + b

def main() raises:
    var p = origin()
    var total = add(p.dist_sq(), 1)
    print(total)

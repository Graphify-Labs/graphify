-- entity Phantom is end entity;
entity Counter is
  port (clk : in bit; value : out integer);
end entity Counter;

architecture RTL of Counter is
  signal n : integer;
begin
  tick: process(clk)
  begin
    if clk'event then n <= n + 1; end if;
  end process;
end architecture RTL;

entity Other is
end entity Other;
architecture RTL of Other is
begin
end architecture RTL;

package Math is
  constant LIMIT : integer := 10;
end package Math;
package body Math is
end package body Math;

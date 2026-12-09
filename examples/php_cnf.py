"""Write the pigeonhole formula PHP(n+1, n) in DIMACS CNF, to try solver jobs on without a formula of your own.

n+1 pigeons, n holes: every pigeon sits in a hole, and no hole holds two pigeons. The formula is unsatisfiable and a
classic hard case for SAT solvers: every resolution refutation of it has exponential size (A. Haken, 1985). The time a
solver needs grows fast with n: CaDiCaL 3.1.0 on an Apple-silicon Mac took 0.2 s for n = 8, about 2 s for n = 9 and
about 35 s for n = 10. Standard library only:

    python3 examples/php_cnf.py 9 > php9.cnf        # PHP(10,9): 90 variables, 415 clauses
"""
import sys


def php_clauses(holes):
    """The clauses of PHP(holes+1, holes); variable i*holes + j + 1 says that pigeon i sits in hole j."""
    pigeons = holes + 1

    def var(i, j):
        return i * holes + j + 1

    clauses = [[var(i, j) for j in range(holes)] for i in range(pigeons)]      # every pigeon sits in a hole
    for j in range(holes):                                                      # no hole holds two pigeons
        for i in range(pigeons):
            for k in range(i + 1, pigeons):
                clauses.append([-var(i, j), -var(k, j)])
    return pigeons * holes, clauses


def main(argv):
    if len(argv) > 2 or (len(argv) == 2 and (not argv[1].isdigit() or int(argv[1]) < 1)):
        sys.stderr.write('usage: python3 php_cnf.py [HOLES]   (a whole number >= 1; default 9)\n')
        return 2
    holes = int(argv[1]) if len(argv) == 2 else 9
    nvars, clauses = php_clauses(holes)
    lines = ['c PHP(%d,%d): %d pigeons, %d hole%s; unsatisfiable' % (holes + 1, holes, holes + 1, holes,
                                                                     '' if holes == 1 else 's'),
             'p cnf %d %d' % (nvars, len(clauses))]
    lines += ['%s 0' % ' '.join(map(str, c)) for c in clauses]
    sys.stdout.write('\n'.join(lines) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

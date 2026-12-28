from types import SimpleNamespace

import numpy as np
import pytest

from thrust_chamber_designer.thermal import section_mesh
from thrust_chamber_designer.thermal.coolant import Coolant
from thrust_chamber_designer.thermal.materials import GRCop42
from thrust_chamber_designer.thermal.regen import HeatTransfer
from thrust_chamber_designer.thermal.section_sim import HeatEquationSolver

WALLS = ('ChamberWall', 'OuterWall', 'CoolantTopWall', 'CoolantSideWall', 'CoolantBottomWall')


@pytest.fixture
def geometry():
    # two sections with the same shape and one with a larger radius
    ones = np.ones(3)
    return SimpleNamespace(geom=np.array([[0.0, 0.02], [0.01, 0.02], [0.02, 0.025]]), h_c=1e-3 * ones, t_w_i=0.9e-3 * ones,
                           t_w_o=1.2e-3 * ones, psi_c=0.35 * 2 * np.pi / 15 * ones, psi_w=0.65 * 2 * np.pi / 15 * ones)


def test_mesh_covers_the_section(geometry):
    mesh = section_mesh.get_section_mesh(0.3e-3, 0, geometry)
    angle = (geometry.psi_c[0] + geometry.psi_w[0]) / 2
    r = 0.02 + np.array([0, 0.9e-3, 1.9e-3, 3.1e-3])
    area = angle / 2 * (r[3]**2 - r[0]**2) - geometry.psi_c[0] / 4 * (r[2]**2 - r[1]**2)
    assert mesh.cell_areas.sum() == pytest.approx(area, rel=1e-3)
    assert mesh.face_lengths[mesh.walls['ChamberWall']].sum() == pytest.approx(angle * r[0], rel=1e-3)
    assert mesh.face_lengths[mesh.walls['CoolantSideWall']].sum() == pytest.approx(1e-3, rel=1e-6)
    # every wall is on the boundary, and the faces inside are interpolated between their two cells
    assert all(np.array_equal(mesh.cell_1[mesh.walls[w]], mesh.cell_2[mesh.walls[w]]) for w in WALLS)
    x = mesh.cell_centres[:, 0]
    assert np.abs(mesh.face_values(x) - mesh.face_centres[:, 0])[mesh.inside].max() < 0.3e-3 / 4


def test_sections_with_the_same_shape_share_a_mesh(geometry, monkeypatch):
    monkeypatch.setattr(section_mesh, '_cache', type(section_mesh._cache)())
    first = section_mesh.get_section_mesh(0.3e-3, 0, geometry)
    assert section_mesh.get_section_mesh(0.3e-3, 1, geometry) is first
    assert section_mesh.get_section_mesh(0.3e-3, 2, geometry) is not first
    assert section_mesh.get_section_mesh(0.4e-3, 0, geometry) is not first
    # only the last one is kept if the meshes are too large
    monkeypatch.setattr(section_mesh, 'CACHE_CELLS', 1)
    section_mesh.get_section_mesh(0.3e-3, 2, geometry)
    assert len(section_mesh._cache) == 1


@pytest.mark.parametrize('dt', [None, 1e-3])
def test_solver_is_the_discretisation_of_fipy(geometry, dt):
    # PyRocket solved the heat equation with FiPy: the same mesh, conductivity and boundary conditions must give the same temperatures
    fipy = pytest.importorskip('fipy')
    from fipy.solvers.scipy import LinearLUSolver

    mesh = section_mesh.get_section_mesh(0.3e-3, 0, geometry)
    rng = np.random.default_rng(1)
    n = len(mesh.cell_1)
    k, h, hT = rng.uniform(280, 330, n), np.zeros(n), np.zeros(n)
    for wall, h_wall, T_wall in zip(WALLS, (6e3, 20, 4e4, 4e4, 5e4), (2600, 288, 330, 330, 330)):
        h[mesh.walls[wall]] = h_wall * rng.uniform(0.8, 1.2, len(mesh.walls[wall]))
        hT[mesh.walls[wall]] = h[mesh.walls[wall]] * T_wall
    T_old = rng.uniform(300, 700, mesh.n_cells)
    capacity = 8790 * 424 / dt if dt else 0.0
    T = mesh.solve(k, h, hT, capacity, T_old if dt else None)

    edges = np.sort(np.stack((mesh.triangles, np.roll(mesh.triangles, -1, axis=1)), axis=2).reshape(-1, 2), axis=1)
    faces, number = np.unique(edges, axis=0, return_inverse=True)
    reference = fipy.meshes.mesh2D.Mesh2D(mesh.vertices.T, faces.T, number.reshape(-1, 3).T)
    np.testing.assert_allclose(np.asarray(reference.faceCenters).T, mesh.face_centres, atol=1e-15)
    var = fipy.CellVariable(mesh=reference, value=T_old)
    face = lambda values: fipy.FaceVariable(mesh=reference, value=values)
    normals = reference.faceNormals
    right = fipy.DiffusionTerm(coeff=face(k)) - fipy.ImplicitSourceTerm(coeff=(face(h) * normals).divergence) + (face(hT) * normals).divergence
    solver = LinearLUSolver(tolerance=1e-13)
    if dt:
        (fipy.TransientTerm(coeff=8790 * 424) == right).solve(var=var, dt=dt, solver=solver)
    else:
        (right == 0).solve(var=var, solver=solver)
    np.testing.assert_allclose(T, np.array(var), rtol=1e-10)


@pytest.mark.parametrize('run_time', ['steady_state', 20.0])
def test_section_heat_balance(geometry, run_time):
    settings = SimpleNamespace(cell_size=0.3e-3, run_time=run_time, max_iter=100, tolerance=1e-8, print_result=False, save_fig=False,
                               log_thermocouples=False, time_step=1e-3, adaptive_up=1.4)
    solver = HeatEquationSolver(0, None, GRCop42, geometry, lambda T, idx: (6e3, 2600.0), lambda T, idx, wall: 4e4, 1e5, 330.0, 288.15, '', settings)
    solver.run_sim()
    lengths = section_mesh.get_section_mesh(0.3e-3, 0, geometry).face_lengths
    walls = section_mesh.get_section_mesh(0.3e-3, 0, geometry).walls
    into = 2 * np.sum(solver.q_chamber * lengths[walls['ChamberWall']])
    out = solver.Q_c + 2 * np.sum(solver.q_outer * lengths[walls['OuterWall']])
    assert out == pytest.approx(into, rel=1e-6)          # the steady state is reached well before 20 s
    assert 330 < solver.coolant_wall_temp < solver.inner_wall_temp < 2600


@pytest.mark.parametrize('fractions', [[1.0, 0.0], [0.8, 0.2]])
def test_boiling_curve(fractions):
    coolant = Coolant(['Ethanol', 'Water'], fractions, 330.0, 40e5)
    sat = coolant.saturation()
    sim = SimpleNamespace(coolant=coolant, sat=sat, Re=9000.0, q_chf_post=None)
    h = 2e4
    T = sat.T_bubble + np.array([-50.0, 0.0, 0.1, 5.0, 40.0, 120.0])
    q, slope = HeatTransfer.heat_flux_boiling(sim, T, np.full(len(T), h))

    # forced convection below the bubble point, and above it the heat flux solves the equation of Liu and Winterton
    np.testing.assert_allclose(q[:2], h * (T[:2] - coolant.T))
    P_r = coolant.P / sat.P_crit
    pool = 55 * P_r**0.12 * (-np.log10(P_r))**(-0.55) * coolant.MW**(-0.5) * q**0.67
    pool /= 1 + pool / q * sat.dT_bp * (1 - np.exp(-q / (sat.rho_l * sat.Hvap * 0.0003)))
    S = 1 / (1 + 0.055 * sim.Re**0.16)
    np.testing.assert_allclose(q[2:]**2, ((h * (T - coolant.T))**2 + (S * pool * (T - sat.T_bubble))**2)[2:], rtol=1e-10)
    assert np.all(slope > 0)

    # post-CHF branch: the heat flux stays at the CHF for 45 K behind the wall temperature at which it is reached, then rises by one CHF in 295 K
    sim.q_chf_post = 1.2 * h * (sat.T_bubble - coolant.T)
    T_chf = np.interp(sim.q_chf_post, q, T)
    fine = np.linspace(sat.T_bubble, T_chf + 40, 20001)
    sim.q_chf_post, q_chf = None, sim.q_chf_post
    T_chf = np.interp(q_chf, HeatTransfer.heat_flux_boiling(sim, fine, np.full(len(fine), h))[0], fine)
    sim.q_chf_post = q_chf
    T = T_chf + np.array([-1.0, 1.0, 44.0, 45.0 + 29.5])
    q, _ = HeatTransfer.heat_flux_boiling(sim, T, np.full(len(T), h))
    assert q[0] < q_chf
    np.testing.assert_allclose(q[1:], q_chf * np.array([1.0, 1.0, 1.1]), rtol=1e-4)

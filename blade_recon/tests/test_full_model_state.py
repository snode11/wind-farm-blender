"""Full model state dimensions and second-bend directions in Fitter."""
from pathlib import Path
import sys, unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from recon import Fitter, Obs, N_STATE
from model import Rotor,TurbineConfig
from camera import build_rig
class FullModelTests(unittest.TestCase):
    def setUp(self):
        rotor=Rotor(TurbineConfig(n_sections=8,n_ring=8))
        cams=build_rig(rotor,back_m=150,down_m=0,yaw_step_deg=10,hfov_deg=60,vfov_deg=60,W=32,H=32)
        self.fitter=Fitter(rotor,cams)
        self.empty=[Obs(np.zeros((c.H,c.W),np.uint8)) for c in cams]
    def test_full_model_preserves_all_three_global_second_bend_directions(self):
        p=np.array([80.]+[0.]*3+[3.]*3+[0.]*3+[.1,-.2,.3])
        state=self.fitter.full(p)
        np.testing.assert_array_equal(state,p)
        self.assertFalse(np.shares_memory(state,p))
        r=self.fitter.residuals(p,self.empty,p,0.)
        self.assertEqual(len(r[-2*N_STATE:]),26)
        x,std,result=self.fitter.solve(self.empty,p,p,max_nfev=2)
        self.assertEqual(len(x),13); self.assertEqual(len(std),13)
        self.assertEqual(result.observation_rank,0)
        self.assertFalse(result.reconstruction_valid)
    def test_full_and_solve_reject_invalid_state_shapes(self):
        for shape in ((10,),(12,),(14,),(),(N_STATE,1),(1,N_STATE)):
            with self.subTest(shape=shape):
                p=np.zeros(shape)
                with self.assertRaisesRegex(ValueError,str(N_STATE)):self.fitter.full(p)
                with self.assertRaises(ValueError):self.fitter.solve(self.empty,p,p,max_nfev=2)
    def test_solve_rejects_invalid_prediction_and_active_shapes(self):
        p=np.zeros(N_STATE)
        for shape in ((10,),(1,),(N_STATE,1)):
            with self.subTest(shape=shape):
                with self.assertRaises(ValueError):self.fitter.solve(self.empty,p,np.zeros(shape),max_nfev=2)
                with self.assertRaises(ValueError):self.fitter.solve(self.empty,p,p,active=np.ones(shape,bool),max_nfev=2)
if __name__=='__main__':unittest.main(verbosity=2)

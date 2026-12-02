import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bot, User, Wrench, Code2, ShieldCheck, Eye, EyeOff, Loader2, Building2 } from 'lucide-react';
import useAuth from '../hooks/useAuth';
import { authService } from '../services/authService.js';
import { getOrgLabels } from '../utils/orgLabels.js';

const DEFAULT_ORGANISATIONS = [
  { organisation_id: 'CTTC', organisation_name: 'CTTC' },
  { organisation_id: '64_SQUARES', organisation_name: 'LKB' },
];

const Login = () => {
  const { login, loading, error: authError, clearError } = useAuth();
  const [organisations, setOrganisations] = useState(DEFAULT_ORGANISATIONS);
  const [selectedOrganisation, setSelectedOrganisation] = useState('CTTC');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState('');
  const [error, setError] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const navigate = useNavigate();

  useEffect(() => {
    let mounted = true;
    authService.getOrganisations()
      .then((res) => {
        if (mounted && Array.isArray(res?.organisations) && res.organisations.length > 0) {
          setOrganisations(res.organisations);
        }
      })
      .catch(() => {
        // Keep safe default CTTC / LKB options if backend is still starting
      });
    return () => { mounted = false; };
  }, []);

  const handleLogin = async () => {
    const trimmedUsername = username.trim();
    const trimmedPassword = password.trim();

    if (!selectedOrganisation || !trimmedUsername || !trimmedPassword || !role) {
      setError('All fields are required');
      return;
    }

    setError('');
    clearError();

    try {
      await login({
        username: trimmedUsername,
        password: trimmedPassword,
        role: role === 'technician' && selectedOrganisation === '64_SQUARES' ? 'developer' : role,
        selected_organisation: selectedOrganisation,
      });

      // Navigate based on role
      if (role === 'user') {
        navigate('/user');
      } else if (role === 'technician' || role === 'developer') {
        navigate('/technician');
      } else if (role === 'admin') {
        navigate('/admin/dashboard');
      }
    } catch (error) {
      setError(error.message || 'Login failed. Please check your credentials.');
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-[#E9F1FA] to-[#00ABE4] p-6">
      <div className="bg-white shadow-xl rounded-2xl p-8 w-full max-w-lg">
        <div className="flex justify-center mb-8">
          <div className="bg-[#00ABE4] p-4 rounded-full">
            <Bot className="w-12 h-12 text-white" />
          </div>
        </div>

        <h2 className="text-3xl font-bold text-center text-gray-800 mb-2">
          Welcome to Autotask
        </h2>
        <p className="text-center text-gray-600 mb-8 text-base">
          Please sign in to continue
        </p>

        {(error || authError) && (
          <div className="mb-6 p-4 bg-red-50 text-red-600 rounded-lg text-center border border-red-200 text-base">
            {error || authError}
          </div>
        )}

        <div className="space-y-6">
          {/* Organisation Selection */}
          <div className="mb-4">
            <label className="block text-gray-700 mb-3 font-semibold text-base">Select Your Organisation</label>
            <div className="grid grid-cols-2 gap-3">
              {organisations.map((org) => {
                const isSelected = selectedOrganisation === org.organisation_id;
                return (
                  <button
                    key={org.organisation_id}
                    type="button"
                    onClick={() => setSelectedOrganisation(org.organisation_id)}
                    className={`p-3.5 border-2 rounded-xl flex items-center justify-center space-x-2.5 transition-all duration-200 cursor-pointer ${isSelected
                        ? 'border-[#00ABE4] bg-[#E9F1FA] shadow-md'
                        : 'border-gray-200 hover:border-gray-300'
                      }`}
                  >
                    <div className={`p-2 rounded-full ${isSelected ? 'bg-[#00ABE4] text-white' : 'bg-gray-100 text-gray-600'
                      }`}>
                      <Building2 className="w-4 h-4" />
                    </div>
                    <span className={`font-medium text-sm ${isSelected ? 'text-[#00ABE4] font-semibold' : 'text-gray-700'
                      }`}>
                      {org.organisation_name}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Enhanced 3-Way Role Selection */}
          {(() => {
            const orgLabels = getOrgLabels(selectedOrganisation);
            const StaffIcon = orgLabels.isLkb ? Code2 : Wrench;
            return (
          <div className="mb-6">
            <label className="block text-gray-700 mb-3 font-semibold text-base">Select Your Role</label>
            <div className="grid grid-cols-3 gap-3">
              <button
                type="button"
                onClick={() => setRole('user')}
                className={`p-3.5 border-2 rounded-xl flex flex-col items-center transition-all duration-200 cursor-pointer ${role === 'user'
                    ? 'border-[#00ABE4] bg-[#E9F1FA] shadow-md'
                    : 'border-gray-200 hover:border-gray-300'
                  }`}
              >
                <div className={`p-2.5 rounded-full mb-2 ${role === 'user' ? 'bg-[#00ABE4] text-white' : 'bg-gray-100 text-gray-600'
                  }`}>
                  <User className="w-5 h-5" />
                </div>
                <span className={`font-medium text-sm ${role === 'user' ? 'text-[#00ABE4] font-semibold' : 'text-gray-600'
                  }`}>{orgLabels.userRole}</span>
              </button>

              <button
                type="button"
                onClick={() => setRole('technician')}
                className={`p-3.5 border-2 rounded-xl flex flex-col items-center transition-all duration-200 cursor-pointer ${role === 'technician'
                    ? 'border-[#00ABE4] bg-[#E9F1FA] shadow-md'
                    : 'border-gray-200 hover:border-gray-300'
                  }`}
              >
                <div className={`p-2.5 rounded-full mb-2 ${role === 'technician' ? 'bg-[#00ABE4] text-white' : 'bg-gray-100 text-gray-600'
                  }`}>
                  <StaffIcon className="w-5 h-5" />
                </div>
                <span className={`font-medium text-sm ${role === 'technician' ? 'text-[#00ABE4] font-semibold' : 'text-gray-600'
                  }`}>{orgLabels.staffRole}</span>
              </button>

              <button
                type="button"
                onClick={() => setRole('admin')}
                className={`p-3.5 border-2 rounded-xl flex flex-col items-center transition-all duration-200 cursor-pointer ${role === 'admin'
                    ? 'border-[#00ABE4] bg-[#E9F1FA] shadow-md'
                    : 'border-gray-200 hover:border-gray-300'
                  }`}
              >
                <div className={`p-2.5 rounded-full mb-2 ${role === 'admin' ? 'bg-[#00ABE4] text-white' : 'bg-gray-100 text-gray-600'
                  }`}>
                  <ShieldCheck className="w-5 h-5" />
                </div>
                <span className={`font-medium text-sm ${role === 'admin' ? 'text-[#00ABE4] font-semibold' : 'text-gray-600'
                  }`}>Admin</span>
              </button>
            </div>
          </div>
            );
          })()}

          {/* Enhanced Username Field with Floating Label */}
          <div className="relative">
            <input
              type="text"
              placeholder=""
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full px-4 py-4 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-[#00ABE4] transition text-base peer"
            />
            <label className={`absolute left-4 text-gray-500 transition-all duration-200 bg-white px-1 text-xs ${username ? '-top-2' : 'top-4 peer-focus:-top-2 peer-focus:text-xs peer-focus:text-[#00ABE4]'
              }`}>
              Username
            </label>
          </div>

          <div className="relative mt-6">
            <input
              type={showPassword ? "text" : "password"}
              placeholder=" "
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full px-4 py-4 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-[#00ABE4] transition text-base peer pr-12"
            />
            <label className={`absolute left-4 text-gray-500 transition-all duration-200 bg-white px-1 text-xs ${password ? '-top-2' : 'top-4 peer-focus:-top-2 peer-focus:text-xs peer-focus:text-[#00ABE4]'
              }`}>
              Password
            </label>
            <button
              type="button"
              onClick={() => setShowPassword(!showPassword)}
              className="absolute right-3 top-1/2 transform -translate-y-1/2 text-gray-400 hover:text-gray-600"
            >
              {showPassword ? <EyeOff className="w-5 h-5" /> : <Eye className="w-5 h-5" />}
            </button>
          </div>

          {/* Enhanced Login Button */}
          <button
            onClick={handleLogin}
            disabled={loading}
            className="w-full bg-[#00ABE4] text-white py-4 rounded-lg font-semibold transition-all duration-300 shadow-md hover:shadow-lg hover:bg-blue-600 text-base transform hover:scale-[1.02] active:scale-[0.98] disabled:opacity-50 disabled:cursor-not-allowed disabled:transform-none"
          >
            {loading ? (
              <div className="flex items-center justify-center space-x-2">
                <Loader2 className="w-5 h-5 animate-spin" />
                <span>Signing In...</span>
              </div>
            ) : (
              'Sign In'
            )}
          </button>
        </div>
      </div>
    </div>
  );
};

export default Login;